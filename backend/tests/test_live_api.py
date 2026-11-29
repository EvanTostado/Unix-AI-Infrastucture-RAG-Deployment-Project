import asyncio
import json
import threading
from unittest.mock import Mock

import httpx
import psycopg2
import pytest
import requests
from fastapi.testclient import TestClient

from backend.ai_client import RetrievedChunk, failure
from backend.app import Settings, create_app, mock_answer
from backend.models import AskRequest, AskResponse, HTTP_STATUS


VALID = {'question': '  Why does this fail?\n', 'code': '"Age: " + 25', 'error': 'TypeError'}
CHUNK = RetrievedChunk(chunk_id='real-1', file_name='python.pdf', content='Convert integers with str().')


def answer():
    payload = mock_answer().model_dump(exclude_unset=True)
    payload.update(status='ok', message='', sources=[{'chunk_id': CHUNK.chunk_id, 'file_name': CHUNK.file_name}])
    return AskResponse.model_validate(payload)


@pytest.fixture
def dependencies(monkeypatch):
    retrieve = Mock(return_value=[CHUNK])
    generate = Mock(return_value=answer())
    monkeypatch.setattr('backend.app.retrieve_chunks', retrieve)
    monkeypatch.setattr('backend.app.ask_rag_llm', generate)
    return retrieve, generate


def test_live_passes_validated_input_and_exact_context_to_generation(dependencies):
    retrieve, generate = dependencies
    with TestClient(create_app(Settings(mock_mode=False))) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == 200
    assert result.json()['status'] == 'ok'
    submission = retrieve.call_args.args[0]
    assert isinstance(submission, AskRequest)
    assert submission.model_dump() == VALID
    retrieve.assert_called_once_with(submission, top_k=2)
    generate.assert_called_once_with(submission, retrieve.return_value)
    assert result.json()['sources'] == [{'chunk_id': 'real-1', 'file_name': 'python.pdf'}]


def test_no_context_skips_generation(dependencies):
    retrieve, generate = dependencies
    retrieve.return_value = []
    with TestClient(create_app(Settings())) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == 200
    assert result.json()['status'] == 'insufficient_context'
    assert result.json()['sources'] == result.json()['sections'] == []
    generate.assert_not_called()


@pytest.mark.parametrize('mock_mode', [True, False])
def test_invalid_input_never_calls_dependencies(dependencies, mock_mode):
    retrieve, generate = dependencies
    with TestClient(create_app(Settings(mock_mode=mock_mode))) as client:
        result = client.post('/api/ask', json={**VALID, 'code': ' '})
    assert result.status_code == 422
    retrieve.assert_not_called()
    generate.assert_not_called()


def test_mock_mode_never_calls_live_dependencies(dependencies):
    retrieve, generate = dependencies
    with TestClient(create_app(Settings(mock_mode=True))) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.json()['status'] == 'mock'
    assert result.json()['sources'] == []
    retrieve.assert_not_called()
    generate.assert_not_called()


@pytest.mark.parametrize('status', ['insufficient_context', 'rate_limited', 'timeout', 'unavailable', 'invalid_ai_response'])
def test_generation_status_preserves_http_mapping(dependencies, status):
    _, generate = dependencies
    generate.return_value = failure(status, 'Helpful message')
    with TestClient(create_app(Settings())) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == HTTP_STATUS[status]
    assert result.json()['status'] == status


@pytest.mark.parametrize('error,status', [
    (requests.Timeout('private timeout'), 'timeout'),
    (psycopg2.errors.QueryCanceled('private timeout'), 'timeout'),
    (psycopg2.OperationalError('private credentials'), 'unavailable'),
    (requests.ConnectionError('private host'), 'unavailable'),
    (ValueError('private embedding'), 'invalid_ai_response'),
    (KeyError('embeddings'), 'invalid_ai_response'),
    (IndexError('empty embedding response'), 'invalid_ai_response'),
])
def test_retrieval_failures_have_safe_envelopes(dependencies, error, status):
    retrieve, generate = dependencies
    retrieve.side_effect = error
    with TestClient(create_app(Settings())) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == HTTP_STATUS[status]
    assert result.json()['status'] == status
    assert result.json()['sources'] == result.json()['sections'] == []
    assert 'private' not in result.text
    generate.assert_not_called()


@pytest.mark.parametrize('code,status', [(429, 'rate_limited'), (408, 'timeout'), (504, 'timeout'), (503, 'unavailable'), (500, 'unavailable')])
def test_embedding_http_failures_keep_status_mapping(dependencies, code, status):
    retrieve, _ = dependencies
    response = requests.Response()
    response.status_code = code
    retrieve.side_effect = requests.HTTPError('private host', response=response)
    with TestClient(create_app(Settings())) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == HTTP_STATUS[status]
    assert result.json()['status'] == status
    assert 'private' not in result.text


def test_both_blocking_dependencies_run_outside_route_event_loop(dependencies):
    retrieve, generate = dependencies
    worker_threads = []

    def retrieve_in_worker(submission, top_k=2):
        with pytest.raises(RuntimeError, match='no running event loop'):
            asyncio.get_running_loop()
        worker_threads.append(threading.get_ident())
        return [CHUNK]

    def generate_in_worker(submission, chunks):
        with pytest.raises(RuntimeError, match='no running event loop'):
            asyncio.get_running_loop()
        worker_threads.append(threading.get_ident())
        return answer()

    retrieve.side_effect = retrieve_in_worker
    generate.side_effect = generate_in_worker
    app = create_app(Settings())
    route_threads = []

    @app.middleware('http')
    async def record_route_thread(request, call_next):
        route_threads.append(threading.get_ident())
        return await call_next(request)

    with TestClient(app) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == 200
    assert len(worker_threads) == 2
    assert all(thread != route_threads[0] for thread in worker_threads)


def test_validation_remains_responsive_during_blocking_retrieval(dependencies):
    retrieve, _ = dependencies
    started = threading.Event()
    release = threading.Event()

    def blocking_retrieval(submission, top_k=2):
        started.set()
        assert release.wait(3), 'Test did not release the retrieval worker'
        return [CHUNK]

    retrieve.side_effect = blocking_retrieval

    async def check():
        app = create_app(Settings())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            pending = asyncio.create_task(client.post('/api/ask', json=VALID))
            try:
                assert await asyncio.to_thread(started.wait, 1)
                invalid = await asyncio.wait_for(client.post('/api/ask', json={}), timeout=1)
                assert invalid.status_code == 422
                assert not pending.done()
            finally:
                release.set()
                result = await pending
            assert result.status_code == 200

    asyncio.run(check())


@pytest.mark.parametrize('quote_id,status', [
    ('q1', 'ok'),
    ('none', 'insufficient_context'),
    ('unknown', 'invalid_ai_response'),
])
def test_live_route_uses_real_generation_client_and_grounding_check(monkeypatch, quote_id, status):
    monkeypatch.setattr('backend.app.retrieve_chunks', lambda _, **kwargs: [CHUNK])
    upstream = Mock()
    upstream.status_code = 200
    upstream.json.return_value = {
        'done': True,
        'response': json.dumps({
            'status': 'ok', 'supporting_quote_id': quote_id, 'message': '',
            'meaning': 'The operands have incompatible types.',
            'cause': 'A string is combined with an integer.',
            'fix': 'Convert the integer with str(25).',
            'reasoning': 'Both operands will be strings.',
            'corrected_code': '"Age: " + str(25)',
        }),
    }
    post = Mock(return_value=upstream)
    monkeypatch.setattr('backend.ai_client.requests.post', post)
    with TestClient(create_app(Settings())) as client:
        result = client.post('/api/ask', json=VALID)
    assert result.status_code == HTTP_STATUS[status]
    assert result.json()['status'] == status
    assert post.call_args.args[0].endswith('/api/generate')
    assert CHUNK.content in post.call_args.kwargs['json']['prompt']
    if status == 'ok':
        assert result.json()['sources'] == [{'chunk_id': CHUNK.chunk_id, 'file_name': CHUNK.file_name}]
    else:
        assert result.json()['sources'] == result.json()['sections'] == []
