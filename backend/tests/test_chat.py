import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from config import Settings
from controllers.chat import get_chat_service
from integrations.chad import ChadClient
from main import app
from services.chat import ChatService
from services.memory import TAIL_LIMIT, Turn, estimate_tokens


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv('DATABASE_URL', '')
    app.dependency_overrides.clear()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_demo_two_consecutive_turns_preserve_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('CHAT_MODE', 'demo')

    first_resp = client.post(
        '/api/chat',
        json={'messages': [{'role': 'user', 'content': 'Что такое FastAPI?'}]},
    )
    assert first_resp.status_code == 200
    first_data = first_resp.json()
    assert first_data['message']['role'] == 'assistant'
    assert 'Что такое FastAPI?' in first_data['message']['content']

    second_resp = client.post(
        '/api/chat',
        json={
            'messages': [
                {'role': 'user', 'content': 'Что такое FastAPI?'},
                first_data['message'],
                {'role': 'user', 'content': 'А как в нём работает DI?'},
            ]
        },
    )
    assert second_resp.status_code == 200
    second_data = second_resp.json()
    assert second_data['message']['role'] == 'assistant'
    assert 'ход 2' in second_data['message']['content']
    assert 'сообщений в контексте: 3' in second_data['message']['content']
    assert 'Что такое FastAPI?' in second_data['message']['content']
    assert 'А как в нём работает DI?' in second_data['message']['content']


@pytest.mark.parametrize(
    'payload',
    [
        {'messages': []},
        {'messages': [{'role': 'user', 'content': '   '}]},
        {'messages': [{'role': 'user', 'content': 123}]},
        {'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': 'hi'}]}]},
        {'messages': [{'role': 'system', 'content': 'hi'}]},
        {'messages': [{'role': 'assistant', 'content': 'hi'}]},
        {
            'messages': [
                {'role': 'user', 'content': 'Привет'},
                {'role': 'assistant', 'content': 'Ответ'},
            ]
        },
    ],
)
def test_validation_rejects_invalid_history(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, payload: dict[str, object]
) -> None:
    monkeypatch.setenv('CHAT_MODE', 'demo')

    resp = client.post('/api/chat', json=payload)
    assert resp.status_code == 422
    body = resp.json()
    assert body['code'] == 'validation_error'
    assert isinstance(body['detail'], str) and body['detail']


def test_chad_mode_requires_api_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('CHAT_MODE', 'chad')
    monkeypatch.delenv('CHAD_API_KEY', raising=False)
    monkeypatch.setenv('CHAD_MODEL', 'gpt-6.2-sol')

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})
    assert resp.status_code == 500
    body = resp.json()
    assert body['code'] == 'configuration_error'
    assert 'CHAD_API_KEY' in body['detail']


def test_chad_mode_requires_model(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('CHAT_MODE', 'chad')
    monkeypatch.setenv('CHAD_API_KEY', 'sk-chad-test-key')
    monkeypatch.delenv('CHAD_MODEL', raising=False)

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})
    assert resp.status_code == 500
    body = resp.json()
    assert body['code'] == 'configuration_error'
    assert 'CHAD_MODEL' in body['detail']


def test_invalid_chat_mode_returns_configuration_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('CHAT_MODE', 'unknown')

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})
    assert resp.status_code == 500
    body = resp.json()
    assert body['code'] == 'configuration_error'
    assert 'CHAT_MODE' in body['detail']


def _override_chad_service(
    transport: httpx.AsyncBaseTransport, *, timeout_seconds: float = 10.0
) -> None:
    settings = Settings(
        chat_mode='chad',
        chad_api_key='sk-chad-secret-test',
        chad_model='gpt-6.2-sol',
        chad_api_base_url='https://ask.chadgpt.ru/api/v1',
        chad_timeout_seconds=timeout_seconds,
    )
    chad_client = ChadClient(
        api_key=settings.chad_api_key,
        base_url=settings.chad_api_base_url,
        transport=transport,
    )
    service = ChatService(settings=settings, chad_client=chad_client)
    app.dependency_overrides[get_chat_service] = lambda: service


def test_chad_mode_success_with_mock_transport(client: TestClient) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured['url'] = str(request.url)
        captured['auth'] = request.headers.get('authorization')
        captured['body'] = json.loads(request.content.decode('utf-8'))
        return httpx.Response(
            200,
            json={
                'choices': [
                    {
                        'index': 0,
                        'message': {'role': 'assistant', 'content': '  Ответ от модели Chad  '},
                    }
                ]
            },
        )

    _override_chad_service(httpx.MockTransport(handler))

    resp = client.post(
        '/api/chat',
        json={
            'messages': [
                {'role': 'user', 'content': 'Привет'},
                {'role': 'assistant', 'content': 'Здравствуйте!'},
                {'role': 'user', 'content': 'Расскажи про FastAPI'},
            ]
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {'message': {'role': 'assistant', 'content': 'Ответ от модели Chad'}}
    assert captured['url'] == 'https://ask.chadgpt.ru/api/v1/chat/completions'
    assert captured['auth'] == 'Bearer sk-chad-secret-test'
    assert captured['body'] == {
        'model': 'gpt-6.2-sol',
        'messages': [
            {'role': 'user', 'content': 'Привет'},
            {'role': 'assistant', 'content': 'Здравствуйте!'},
            {'role': 'user', 'content': 'Расскажи про FastAPI'},
        ],
        'stream': False,
    }


@pytest.mark.parametrize(
    ('upstream_status', 'upstream_body', 'expected_status', 'expected_code'),
    [
        (
            401,
            {
                'error': {
                    'message': 'RAW_SECRET_TEXT invalid key sk-chad-secret-test',
                    'type': 'invalid_api_key',
                }
            },
            502,
            'chad_auth_error',
        ),
        (
            403,
            {'error': {'message': 'RAW_FORBIDDEN', 'type': 'permission_denied'}},
            502,
            'chad_auth_error',
        ),
        (
            429,
            {'error': {'message': 'RAW_QUOTA_INTERNAL_DETAILS', 'type': 'insufficient_quota'}},
            429,
            'chad_quota_exceeded',
        ),
        (
            404,
            {
                'error': {
                    'message': 'RAW_MODEL_DETAILS',
                    'type': 'model_not_found',
                    'param': 'model',
                }
            },
            502,
            'chad_model_error',
        ),
        (
            503,
            {'error': {'message': 'RAW_UPSTREAM_TRACEBACK'}},
            503,
            'chad_unavailable',
        ),
    ],
)
def test_chad_http_errors_hide_raw_provider_payload(
    client: TestClient,
    upstream_status: int,
    upstream_body: dict[str, object],
    expected_status: int,
    expected_code: str,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(upstream_status, json=upstream_body)

    _override_chad_service(httpx.MockTransport(handler))

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})
    assert resp.status_code == expected_status
    body = resp.json()
    assert body['code'] == expected_code
    assert 'RAW_' not in body['detail']
    assert 'sk-chad-secret-test' not in json.dumps(body)


def test_chad_network_and_timeout_and_malformed_errors(client: TestClient) -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout('timed out', request=request)

    _override_chad_service(httpx.MockTransport(timeout_handler))
    resp_timeout = client.post(
        '/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]}
    )
    assert resp_timeout.status_code == 504
    assert resp_timeout.json()['code'] == 'chad_timeout'

    def connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('connection refused', request=request)

    _override_chad_service(httpx.MockTransport(connect_error_handler))
    resp_connect = client.post(
        '/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]}
    )
    assert resp_connect.status_code == 503
    assert resp_connect.json()['code'] == 'chad_unavailable'

    def malformed_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={'choices': []})

    _override_chad_service(httpx.MockTransport(malformed_handler))
    resp_malformed = client.post(
        '/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]}
    )
    assert resp_malformed.status_code == 503
    assert resp_malformed.json()['code'] == 'chad_unavailable'


def test_long_guest_history_is_cut_by_tokens_between_pairs(client: TestClient) -> None:
    captured: list[list[dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode('utf-8'))['messages'])
        return httpx.Response(
            200,
            json={'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Ок'}}]},
        )

    _override_chad_service(httpx.MockTransport(handler))
    history = [
        {'role': role, 'content': 'т' * 2000} for _ in range(20) for role in ('user', 'assistant')
    ]

    resp = client.post(
        '/api/chat', json={'messages': [*history, {'role': 'user', 'content': 'Вопрос'}]}
    )

    assert resp.status_code == 200
    sent = captured[0]
    assert sent[0]['role'] == 'user'
    assert sent[-1]['content'] == 'Вопрос'
    assert sum(estimate_tokens(item['content']) for item in sent[:-1]) <= TAIL_LIMIT


def test_too_long_guest_message_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('CHAT_MODE', 'demo')

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'т' * 20_001}]})

    assert resp.status_code == 422
    assert resp.json()['code'] == 'validation_error'


def test_context_overflow_is_not_reported_as_outage(client: TestClient) -> None:
    error = {'type': 'invalid_request_error', 'code': 'context_length_exceeded'}
    _override_chad_service(
        httpx.MockTransport(lambda _: httpx.Response(400, json={'error': error}))
    )

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})

    assert resp.status_code == 413
    assert resp.json()['code'] == 'context_too_long'


def test_timeout_limits_whole_call_and_not_only_silence(client: TestClient) -> None:
    async def slow_handler(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Поздно'}}]})

    _override_chad_service(httpx.MockTransport(slow_handler), timeout_seconds=0.05)

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})

    assert resp.status_code == 504
    assert resp.json()['code'] == 'chad_timeout'


def _summary_service(handler, fast_model: str = 'fast') -> ChatService:
    settings = Settings(
        chat_mode='chad',
        chad_api_key='key',
        chad_model='strong',
        chad_api_base_url='https://chad.test',
        chad_timeout_seconds=10.0,
        chad_fast_model=fast_model,
    )
    client = ChadClient(api_key='key', transport=httpx.MockTransport(handler))
    return ChatService(settings=settings, chad_client=client)


@pytest.mark.parametrize(('fast_model', 'expected'), [('fast', 'fast'), ('', 'strong')])
async def test_summary_uses_fast_model_when_configured(fast_model: str, expected: str) -> None:
    models = []

    def handler(request: httpx.Request) -> httpx.Response:
        models.append(json.loads(request.content)['model'])
        return httpx.Response(200, json={'choices': [{'message': {'content': ' Зовут Илья '}}]})

    service = _summary_service(handler, fast_model)

    assert await service.summarize(None, [Turn(1, 'Я Илья', 'Привет')]) == 'Зовут Илья'
    assert models == [expected]


async def test_failed_summary_returns_none() -> None:
    service = _summary_service(lambda _: httpx.Response(500, json={}))
    assert await service.summarize(None, [Turn(1, 'Я Илья', 'Привет')]) is None


def test_rejected_request_does_not_suggest_plain_retry(client: TestClient) -> None:
    # Real Chad answer to a request of about a million tokens, recorded on 2026-12-03.
    error = {
        'message': 'Upstream request failed with status 400.',
        'type': 'invalid_request_error',
        'param': None,
        'code': None,
    }
    _override_chad_service(
        httpx.MockTransport(lambda _: httpx.Response(400, json={'error': error}))
    )

    resp = client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'Привет'}]})

    assert resp.status_code == 422
    assert resp.json()['code'] == 'request_rejected'
