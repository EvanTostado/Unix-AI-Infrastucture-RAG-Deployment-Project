"""Query construction, parameter binding, result order, and failure handling."""

import json
import os
import unittest
from unittest.mock import patch

import psycopg2
import requests

from backend.ai_client import RetrievedChunk
from backend.models import AskRequest, Source
from backend.retrieval import (
    DEFAULT_MAX_DISTANCE, MAX_QUERY_CHARS, RetrievalHit, build_retrieval_query,
    retrieve_chunks, retrieve_hits,
)


REQUEST = AskRequest(question='Why does this fail?', code='"Age: " + 25', error='TypeError')
VECTOR = [1.0] + [0.0] * 767


class QueryTests(unittest.TestCase):
    def test_maximum_input_preserves_all_fields_and_exception_tail(self):
        request = AskRequest(question='question ' * 222, code='code ' * 2400,
                             error='traceback\n' + 'x' * 7900 + '\nTypeError: final error')
        query = build_retrieval_query(request)
        self.assertLessEqual(len(query), MAX_QUERY_CHARS)
        for value in ('Question:', 'question', 'Error:', 'traceback', 'TypeError: final error', 'Code:', 'code'):
            self.assertIn(value, query)

    def test_traceback_targets_code_beyond_the_truncation_boundary(self):
        lines = [''] + [f'# padding line {index}' for index in range(300)]
        lines[200] = 'failing_operation()'
        request = REQUEST.model_copy(update={'code': '\n'.join(lines),
                                              'error': 'File "main.py", line 201, in main\nTypeError'})
        self.assertIn('failing_operation()', build_retrieval_query(request))

    def test_out_of_range_traceback_preserves_code_start_and_end(self):
        request = REQUEST.model_copy(update={'code': 'START\n' + 'x' * 6000 + '\nEND',
                                              'error': 'File "library.py", line 99999'})
        query = build_retrieval_query(request)
        self.assertIn('START', query)
        self.assertIn('END', query)


class SearchTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'DB_NAME': 'testdb', 'DB_USER': 'tester', 'DB_PASSWORD': 'test-only'})
        env.start()
        self.addCleanup(env.stop)
        embed_patch = patch('backend.retrieval.get_embedding', return_value=VECTOR)
        self.embed = embed_patch.start()
        self.addCleanup(embed_patch.stop)
        db_patch = patch('backend.retrieval.psycopg2.connect')
        self.connect = db_patch.start()
        self.addCleanup(db_patch.stop)
        self.connection = self.connect.return_value
        self.connection.__enter__.return_value = self.connection
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.fetchall.return_value = []

    def test_results_keep_distance_order_metadata_and_bound_parameters(self):
        self.cursor.fetchall.return_value = [
            ('near', 'nearest text', {'file_name': 'book.pdf'}, 0.12),
            ('far', 'further text', None, 0.47),
        ]
        request = REQUEST.model_copy(update={'question': "What about '; DROP TABLE embeddings; --?"})
        hits = retrieve_hits(request)
        sql, parameters = self.cursor.execute.call_args.args
        self.assertIn('embedding <=> %s::vector AS distance', sql)
        self.assertIn('ORDER BY distance ASC', sql)
        self.assertIn('LIMIT %s', sql)
        self.assertNotIn('DROP TABLE', sql)
        self.assertEqual(json.loads(parameters[0]), VECTOR)
        self.assertEqual(parameters[1], 4)
        self.embed.assert_called_once_with(build_retrieval_query(request))
        self.assertEqual([hit.id for hit in hits], ['near', 'far'])
        self.assertEqual([hit.distance for hit in hits], [0.12, 0.47])
        self.assertEqual(hits[0].metadata, {'file_name': 'book.pdf'})
        self.assertEqual(hits[1].metadata, {})
        self.connection.close.assert_called_once()

    def test_empty_database_returns_empty_hits(self):
        self.assertEqual(retrieve_hits(REQUEST, top_k=2), [])
        self.assertEqual(self.cursor.execute.call_args.args[1][1], 2)

    def test_invalid_limits_fail_before_embedding_or_database_access(self):
        for top_k in (0, -1, 21, 1.5, True, '4'):
            with self.subTest(top_k=top_k), self.assertRaises(ValueError):
                retrieve_hits(REQUEST, top_k=top_k)
        self.embed.assert_not_called()
        self.connect.assert_not_called()

    def test_invalid_vectors_fail_before_database_access(self):
        for vector in ([1.0], [0.0] * 768, [float('nan')] * 768,
                       [float('inf')] * 768, [True] * 768):
            self.embed.return_value = vector
            with self.subTest(value=str(vector)[:30]), self.assertRaises(ValueError):
                retrieve_hits(REQUEST)
        self.connect.assert_not_called()

    def test_database_error_propagates_and_connection_closes(self):
        self.cursor.execute.side_effect = psycopg2.OperationalError('unavailable')
        with self.assertRaises(psycopg2.OperationalError):
            retrieve_hits(REQUEST)
        self.connection.close.assert_called_once()

    def test_embedding_error_propagates_without_database_access(self):
        self.embed.side_effect = requests.Timeout('embedding unavailable')
        with self.assertRaises(requests.Timeout):
            retrieve_hits(REQUEST)
        self.connect.assert_not_called()


class ChunkMappingTests(unittest.TestCase):
    def setUp(self):
        hits_patch = patch('backend.retrieval.retrieve_hits')
        self.hits = hits_patch.start()
        self.addCleanup(hits_patch.stop)

    def hit(self, metadata=None, distance=0.2, id='chunk-1'):
        return RetrievalHit(id=id, text='Supporting documentation', metadata=metadata or {}, distance=distance)

    def test_rows_map_to_generation_ready_chunks_and_prefer_file_name(self):
        self.hits.return_value = [self.hit({
            'file_name': 'preferred.pdf', 'source': '/data/documents/fallback.pdf',
            'title': 'Python types',
        })]
        chunks = retrieve_chunks(REQUEST)
        self.assertEqual(chunks, [RetrievedChunk(
            chunk_id='chunk-1', content='Supporting documentation',
            file_name='preferred.pdf', title='Python types',
        )])
        # The existing generation client can turn this into a Source without
        # leaking raw metadata or a distance into the strict public contract.
        source = Source.model_validate(chunks[0].model_dump(exclude={'content'}, exclude_unset=True))
        self.assertEqual(source.chunk_id, 'chunk-1')
        self.hits.assert_called_once_with(REQUEST, 4)

    def test_missing_or_blank_filename_uses_source_basename(self):
        for metadata in (
            {'source': '/data/documents/book.pdf'},
            {'file_name': ' ', 'source': '/data/documents/book.pdf'},
            {'source': r'C:\documents\book.pdf'},
        ):
            with self.subTest(metadata=metadata):
                self.hits.return_value = [self.hit(metadata)]
                chunk = retrieve_chunks(REQUEST)[0]
                self.assertEqual(chunk.file_name, 'book.pdf')
                self.assertNotIn('title', chunk.model_fields_set)

    def test_blank_title_is_omitted(self):
        self.hits.return_value = [self.hit({'file_name': 'book.pdf', 'title': ' '})]
        self.assertNotIn('title', retrieve_chunks(REQUEST)[0].model_fields_set)

    def test_missing_citation_name_is_not_invented(self):
        self.hits.return_value = [self.hit(), self.hit({'source': '/'})]
        self.assertEqual(retrieve_chunks(REQUEST), [])

    def test_default_cutoff_filters_weak_hits_and_keeps_order(self):
        self.hits.return_value = [
            self.hit({'file_name': 'book.pdf'}, 0.2, 'nearest'),
            self.hit({'file_name': 'book.pdf'}, DEFAULT_MAX_DISTANCE, 'boundary'),
            self.hit({'file_name': 'book.pdf'}, 0.4, 'weak'),
        ]
        self.assertEqual([c.chunk_id for c in retrieve_chunks(REQUEST)], ['nearest', 'boundary'])
        self.assertEqual(len(retrieve_chunks(REQUEST, max_distance=None)), 3)

    def test_four_weak_matches_produce_no_context(self):
        self.hits.return_value = [self.hit({'file_name': 'book.pdf'}, 0.45, str(i)) for i in range(4)]
        self.assertEqual(retrieve_chunks(REQUEST), [])

    def test_nonfinite_scores_are_never_context(self):
        self.hits.return_value = [self.hit({'file_name': 'book.pdf'}, float('nan'))]
        self.assertEqual(retrieve_chunks(REQUEST, max_distance=None), [])

    def test_invalid_cutoff_fails_before_embedding_or_search(self):
        for value in (-0.1, 2.1, True, '0.3', float('nan'), float('inf')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                retrieve_chunks(REQUEST, max_distance=value)
        self.hits.assert_not_called()


if __name__ == '__main__':
    unittest.main()
