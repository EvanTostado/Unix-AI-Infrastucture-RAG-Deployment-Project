import json
from unittest.mock import Mock

import pytest

from backend.ai_client import EXAMPLE_REQUEST, RetrievedChunk, ask_rag_llm, quote_candidates


CHUNKS = [
    RetrievedChunk(chunk_id='cause', file_name='book.pdf', content=(
        'Concatenating a number with a string produces a TypeError: '
        '>>> num_pancakes = 10 >>> "pancakes" + num_pancakes')),
    RetrievedChunk(chunk_id='conversion', file_name='book.pdf', content=(
        'To build the string, convert num_pancakes using str(): '
        '>>> num_pancakes = 10. You can also call str() on a number literal: '
        '>>> str(10). str() can handle arithmetic expressions.')),
]


def generated(**changes):
    data = dict(
        status='ok', supporting_quote_id='q1', message='',
        meaning='Python cannot concatenate a string and an integer.',
        cause='The + operator combines the string "Age: " with the integer 25.',
        fix='Convert 25 to a string using str().',
        reasoning='str(25) produces a string so both operands are strings.',
        corrected_code='"Age: " + str(25)',
    )
    data.update(changes)
    return data


@pytest.fixture
def upstream(monkeypatch):
    response = Mock(status_code=200)
    response.json.return_value = {'done': True, 'response': json.dumps(generated())}
    post = Mock(return_value=response)
    monkeypatch.setattr('backend.ai_client.requests.post', post)
    return post, response


def test_quote_candidates_are_exact_and_do_not_include_book_example_variables():
    candidates, foreign_names = quote_candidates(EXAMPLE_REQUEST, CHUNKS)
    assert foreign_names == {'num_pancakes'}
    assert candidates
    assert any('TypeError' in c['text'] for c in candidates.values())
    assert any('str() on a number literal' in c['text'] for c in candidates.values())
    for candidate in candidates.values():
        source = next(c for c in CHUNKS if c.chunk_id == candidate['chunk_id'])
        assert candidate['text'] in source.content
        assert 'num_pancakes' not in candidate['text']


def test_user_variable_is_not_mistaken_for_an_unrelated_book_example():
    request = EXAMPLE_REQUEST.model_copy(update={'code': '"pancakes" + num_pancakes'})
    _, foreign_names = quote_candidates(request, CHUNKS)
    assert 'num_pancakes' not in foreign_names


def test_selected_quote_id_resolves_to_real_source_and_corrected_code_is_renderable(upstream):
    post, _ = upstream
    result = ask_rag_llm(EXAMPLE_REQUEST, CHUNKS)
    assert result.status == 'ok'
    assert result.sections[2].code == '"Age: " + str(25)'
    assert result.sources and all(s.file_name == 'book.pdf' for s in result.sources)
    payload = post.call_args.kwargs['json']
    enum = payload['format']['properties']['supporting_quote_id']['enum']
    assert 'q1' in enum and 'none' in enum
    assert 'num_pancakes' not in payload['prompt']
    assert '25' in payload['prompt'] and 'Age:' in payload['prompt']


@pytest.mark.parametrize('changes,status', [
    ({'supporting_quote_id': 'none'}, 'insufficient_context'),
    ({'supporting_quote_id': 'invented'}, 'invalid_ai_response'),
    ({'cause': 'num_pancakes is an integer.'}, 'invalid_ai_response'),
    ({'corrected_code': 'str('}, 'invalid_ai_response'),
    ({'corrected_code': ''}, 'invalid_ai_response'),
    ({'status': 'insufficient_context'}, 'insufficient_context'),
])
def test_invalid_or_unsupported_answers_are_not_passed_through(upstream, changes, status):
    _, response = upstream
    response.json.return_value['response'] = json.dumps(generated(**changes))
    result = ask_rag_llm(EXAMPLE_REQUEST, CHUNKS)
    assert result.status == status
    assert result.sections == result.sources == []


def test_no_excerpts_means_no_generation_request(upstream):
    post, _ = upstream
    assert ask_rag_llm(EXAMPLE_REQUEST, []).status == 'insufficient_context'
    unrelated = RetrievedChunk(chunk_id='empty', file_name='book.pdf', content='Page 1.')
    assert ask_rag_llm(EXAMPLE_REQUEST, [unrelated]).status == 'insufficient_context'
    post.assert_not_called()
