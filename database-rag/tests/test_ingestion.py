"""Run inside ingestion image; database tests use a session-local temp table."""

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import psycopg2

from ingestion.batch import BatchProcessor, DocumentStatus
from ingestion.chunker import RecursiveCharacterChunker
from ingestion.validation import validate_embeddings
from ingestion.vector_store import PgVectorStore


VECTOR = [1.0] + [0.0] * 767


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.store = PgVectorStore()
        with self.store.conn, self.store.conn.cursor() as cursor:
            cursor.execute("""
                CREATE TEMP TABLE embeddings (
                    id TEXT PRIMARY KEY,
                    text TEXT NOT NULL CHECK (text <> 'fail'),
                    metadata JSONB,
                    embedding VECTOR(768)
                )
            """)
        self.addCleanup(self.store.close)

    def chunks(self, text='original document'):
        return RecursiveCharacterChunker().chunk(text, {"source": "book.pdf"})

    def write(self, chunks):
        self.store.replace_document(
            'book.pdf', [c.chunk_id for c in chunks],
            [VECTOR for c in chunks], [c.text for c in chunks],
            [c.metadata for c in chunks],
        )

    def test_failed_replacement_rolls_back_and_connection_recovers(self):
        original = self.chunks()
        self.write(original)
        with self.assertRaises(psycopg2.IntegrityError):
            self.write(self.chunks('fail'))
        self.assertTrue(self.store.document_is_current('book.pdf', [original[0].chunk_id]))
        replacement = self.chunks('updated document')
        self.write(replacement)
        with self.store.conn, self.store.conn.cursor() as cursor:
            cursor.execute('SELECT text FROM embeddings')
            self.assertEqual(cursor.fetchall(), [('updated document',)])

    def test_missing_chunk_requires_reingestion(self):
        chunks = self.chunks()
        self.write(chunks)
        with self.store.conn, self.store.conn.cursor() as cursor:
            cursor.execute('DELETE FROM embeddings')
        self.assertFalse(self.store.document_is_current('book.pdf', [chunks[0].chunk_id]))

    def test_invalid_batch_preserves_existing_document(self):
        chunks = self.chunks()
        self.write(chunks)
        with self.assertRaises(ValueError):
            self.store.replace_document('book.pdf', ['new'], [], ['new'], [{'source': 'book.pdf'}])
        self.assertTrue(self.store.document_is_current('book.pdf', [chunks[0].chunk_id]))

    def test_repeat_write_has_no_duplicates(self):
        chunks = self.chunks()
        self.write(chunks)
        self.write(chunks)
        with self.store.conn, self.store.conn.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM embeddings')
            self.assertEqual(cursor.fetchone()[0], len(chunks))

    def test_text_and_metadata_lengths_are_validated(self):
        for texts, metadata in [([], [{}]), (['text'], [])]:
            with self.subTest(texts=texts, metadata=metadata), self.assertRaises(ValueError):
                self.store.add_batch(['id'], [VECTOR], texts, metadata)


class PipelineTests(unittest.TestCase):
    def test_stale_checkpoint_is_ignored_and_repeat_uses_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf = root / 'book.pdf'
            pdf.touch()
            (root / 'processed_files.json').write_text(json.dumps([str(pdf)]))
            document = SimpleNamespace(content='Python text', metadata={}, file_type='application/pdf')
            registry = SimpleNamespace(get_extractor=lambda _: SimpleNamespace(extract=lambda _: document))
            from unittest.mock import Mock
            store = Mock()
            store.document_is_current.side_effect = [False, True]
            embed = Mock(return_value=[VECTOR])
            processor = BatchProcessor(registry, RecursiveCharacterChunker(), embed, store,
                                       max_workers=1, checkpoint_dir=root)
            first = asyncio.run(processor.process_directory(root))
            second = asyncio.run(processor.process_directory(root))
            self.assertEqual(first[0].status, DocumentStatus.COMPLETED)
            self.assertEqual(second[0].status, DocumentStatus.SKIPPED)
            embed.assert_called_once()
            store.replace_document.assert_called_once()
            self.assertEqual(json.loads((root / 'processed_files.json').read_text()), [str(pdf)])

    def test_invalid_vectors_are_rejected(self):
        for vectors in [[], [[1.0]], [[0.0] * 768], [[float('nan')] * 768],
                        [[float('inf')] * 768], [[True] * 768], [['x'] * 768]]:
            with self.subTest(vectors=str(vectors)[:40]), self.assertRaises(ValueError):
                validate_embeddings(vectors, 1)
        validate_embeddings([VECTOR], 1)

    def test_embeddings_are_batched_without_losing_order(self):
        import main
        with patch.object(main.requests, 'post') as post:
            post.return_value.json.side_effect = [
                {'embeddings': [VECTOR] * 16}, {'embeddings': [[2.0] + [0.0] * 767]}]
            texts = [f'chunk {index}' for index in range(17)]
            result = main.create_embedding_function()(texts)
            self.assertEqual(len(result), 17)
            self.assertEqual(result[-1][0], 2.0)
            self.assertEqual(post.call_args_list[0].kwargs['json']['input'], texts[:16])
            self.assertEqual(post.call_args_list[1].kwargs['json']['input'], texts[16:])

    def test_partial_embedding_response_fails_before_writes(self):
        import main
        with patch.object(main.requests, 'post') as post:
            post.return_value.json.return_value = {'embeddings': [VECTOR]}
            with self.assertRaises(ValueError):
                main.create_embedding_function()(['first', 'second'])

    def test_chunk_metadata_is_independent_and_has_offsets(self):
        chunks = RecursiveCharacterChunker(chunk_size=20, chunk_overlap=5).chunk(
            'Python documentation. ' * 5, {'source': '/data/documents/book.pdf', 'file_name': 'book.pdf'})
        self.assertGreater(len(chunks), 1)
        for index, chunk in enumerate(chunks):
            self.assertEqual(chunk.metadata['chunk_index'], index)
            self.assertEqual(chunk.metadata['end_char'] - chunk.metadata['start_char'], len(chunk.text))
            self.assertEqual(chunk.metadata['source_name'], 'book.pdf')
        self.assertIsNot(chunks[0].metadata, chunks[1].metadata)

    def test_failed_job_returns_nonzero_and_closes_store(self):
        import main
        with patch.object(main, 'PgVectorStore') as store, patch.object(main, 'BatchProcessor') as processor:
            processor.return_value.process_directory = AsyncMock(return_value=[
                SimpleNamespace(status=DocumentStatus.FAILED, file_path='bad.pdf', error_message='bad PDF')])
            processor.return_value.summary.return_value = {'failed': 1}
            self.assertEqual(asyncio.run(main.main()), 1)
            store.return_value.close.assert_called_once()

    def test_unexpected_job_error_still_closes_store(self):
        import main
        with patch.object(main, 'PgVectorStore') as store, patch.object(main, 'BatchProcessor') as processor:
            processor.return_value.process_directory = AsyncMock(side_effect=RuntimeError('interrupted'))
            with self.assertRaises(RuntimeError):
                asyncio.run(main.main())
            store.return_value.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
