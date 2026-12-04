import asyncio
import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from config import Settings
from controllers.chat import get_chat_service
from db import create_engine
from main import app
from models import Chat, User
from services.chat import ChatService, ChatServiceError, GenerationResult


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str]]:
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to a migrated PostgreSQL test database.')
    monkeypatch.setenv('DATABASE_URL', url)
    monkeypatch.setenv('CHAT_MODE', 'demo')
    monkeypatch.setenv('SESSION_COOKIE_SECURE', '0')
    suffix = f'{uuid4().hex}@example.com'

    async def clean_up() -> None:
        engine = create_engine()
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    delete(User).where(User.email.in_([f'first-{suffix}', f'second-{suffix}']))
                )
        finally:
            await engine.dispose()

    try:
        with TestClient(app) as test_client:
            yield test_client, suffix
    finally:
        app.dependency_overrides.clear()
        asyncio.run(clean_up())


def make_account(client: TestClient, email: str):
    return client.post(
        '/api/auth/register',
        json={'email': email, 'password': 'test-password', 'display_name': 'Interview Test'},
    )


def test_account_session_is_persistent_and_revocable(client):
    api, suffix = client
    email = f'first-{suffix}'
    assert api.get('/api/auth/me').status_code == 401
    assert (
        api.post(
            '/api/chat',
            json={
                'messages': [{'role': 'user', 'content': 'Без входа'}],
            },
        ).status_code
        == 401
    )
    result = make_account(api, email)
    assert result.status_code == 201, result.text
    assert result.json() == {'email': email, 'display_name': 'Interview Test'}
    assert 'HttpOnly' in result.headers['set-cookie']
    assert 'SameSite=lax' in result.headers['set-cookie']
    assert result.headers['cache-control'] == 'no-store'
    token = api.cookies.get('session_token')
    assert api.get('/api/auth/me').status_code == 200
    assert make_account(api, email.upper()).status_code == 409
    assert api.post('/api/auth/logout').status_code == 204
    api.cookies.set('session_token', token, domain='testserver.local')
    assert api.get('/api/auth/me').status_code == 401
    api.cookies.clear()
    assert (
        api.post('/api/auth/login', json={'email': email, 'password': 'wrong'}).status_code == 401
    )
    assert (
        api.post(
            '/api/auth/login',
            json={
                'email': email.upper(),
                'password': 'test-password',
            },
        ).status_code
        == 200
    )
    assert api.get('/api/auth/me').json()['email'] == email


def test_persistent_history_retries_and_owner_isolation(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = str(uuid4())
    for _ in range(2):
        assert api.post('/api/chats', json={'id': chat_id}).json()['id'] == chat_id
    url = f'/api/chats/{chat_id}'
    turn = {'id': str(uuid4()), 'content': 'Первый вопрос'}

    async def unavailable(*_, **__):
        raise ChatServiceError(503, 'chad_unavailable', 'Попробуйте ещё раз.')

    service = ChatService()
    service.generate_reply = unavailable
    app.dependency_overrides[get_chat_service] = lambda: service
    assert api.post(f'{url}/messages', json=turn).status_code == 503
    assert api.get(url).json()['messages'] == []
    app.dependency_overrides.clear()

    assert api.post(f'{url}/messages', json={**turn, 'content': '  '}).status_code == 422
    first = api.post(f'{url}/messages', json=turn)
    assert first.status_code == 200, first.text
    assert first.json()['chat']['title'] == 'Первый вопрос'
    assert api.post(f'{url}/messages', json=turn).json() == first.json()
    assert api.post(f'{url}/messages', json={**turn, 'content': 'Другой'}).status_code == 409
    second = api.post(f'{url}/messages', json={'id': str(uuid4()), 'content': 'Уточнение'})
    assert second.status_code == 200, second.text
    messages = second.json()['messages']
    assert [message['role'] for message in messages] == ['user', 'assistant'] * 2
    assert 'предыдущий вопрос' in messages[-1]['content'].lower()
    assert 'Первый вопрос' in messages[-1]['content']

    first_token = api.cookies.get('session_token')
    api.cookies.clear()
    assert make_account(api, f'second-{suffix}').status_code == 201
    assert api.get('/api/chats').json() == []
    assert api.get(url).status_code == 404
    assert api.patch(url, json={'title': 'Чужой'}).status_code == 404
    assert api.post(f'{url}/messages', json=turn).status_code == 404
    assert api.delete(url).status_code == 404

    api.cookies.clear()
    api.cookies.set('session_token', first_token, domain='testserver.local')
    assert api.get(url).json()['messages'] == messages
    assert api.patch(url, json={'title': 'Мой чат'}).json()['title'] == 'Мой чат'
    assert api.delete(url).status_code == 204
    assert api.get(url).status_code == 404
    assert api.get('/api/chats').json() == []


def test_concurrent_turn_retries_against_current_history(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    barrier = Barrier(2)
    original_service = ChatService()
    calls = 0

    class ConcurrentChatService(ChatService):
        async def generate_reply(self, history, *, model_mode='auto'):
            nonlocal calls
            calls += 1
            if calls <= 2:
                await asyncio.to_thread(barrier.wait, 5)
            return await original_service.generate_reply(history, model_mode=model_mode)

    app.dependency_overrides[get_chat_service] = lambda: ConcurrentChatService()
    turns = [{'id': str(uuid4()), 'content': content} for content in ('Первый', 'Второй')]
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda turn: api.post(url, json=turn), turns))
    assert [response.status_code for response in responses] == [200, 200]
    assert calls == 3
    assert sorted(len(response.json()['messages']) for response in responses) == [2, 4]
    app.dependency_overrides.clear()
    restored = api.get(f'/api/chats/{chat_id}')
    assert restored.status_code == 200
    assert len(restored.json()['messages']) == 4


def test_saved_chat_applies_sliding_window_while_keeping_full_history(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'

    seen_contexts: list[list[dict[str, str]]] = []

    class SpyChatService(ChatService):
        async def generate_reply(
            self, history: list[dict[str, str]], *, model_mode='auto'
        ) -> GenerationResult:
            seen_contexts.append(list(history))
            return GenerationResult(
                content=f'Ответ #{len(seen_contexts)} (контекст: {len(history)})',
                model='test',
                model_mode=model_mode,
                route_reason='test',
                latency_ms=1,
            )

    app.dependency_overrides[get_chat_service] = lambda: SpyChatService()

    r1 = api.post(url, json={'id': str(uuid4()), 'content': 'Меня зовут Илья', 'memory_limit': 3})
    assert r1.status_code == 200
    r2 = api.post(url, json={'id': str(uuid4()), 'content': 'Я пишу на Python', 'memory_limit': 3})
    assert r2.status_code == 200
    r3 = api.post(url, json={'id': str(uuid4()), 'content': 'Что ты помнишь?', 'memory_limit': 3})
    assert r3.status_code == 200
    r4 = api.post(url, json={'id': str(uuid4()), 'content': 'Без истории', 'memory_limit': 1})
    assert r4.status_code == 200

    assert len(seen_contexts[0]) == 1
    assert len(seen_contexts[1]) == 3
    assert seen_contexts[2] == [
        {'role': 'user', 'content': 'Я пишу на Python'},
        {'role': 'assistant', 'content': 'Ответ #2 (контекст: 3)'},
        {'role': 'user', 'content': 'Что ты помнишь?'},
    ]
    assert seen_contexts[3] == [{'role': 'user', 'content': 'Без истории'}]
    assert len(r4.json()['messages']) == 8
    assert len(api.get(f'/api/chats/{chat_id}').json()['messages']) == 8
    invalid = api.post(url, json={'id': str(uuid4()), 'content': 'Ок', 'memory_limit': 0})
    assert invalid.status_code == 422


def test_saved_chat_auto_memory_is_versioned_and_idempotent(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    settings = Settings(
        chat_mode='demo',
        chad_api_key='',
        chad_model='',
        chad_api_base_url='',
        chad_timeout_seconds=1,
        context_recent_turns=1,
        summary_batch=1,
    )
    contexts: list[list[dict[str, str]]] = []

    class MemoryChatService(ChatService):
        async def generate_reply(self, history, *, model_mode='auto'):
            contexts.append(list(history))
            return await super().generate_reply(history, model_mode=model_mode)

    app.dependency_overrides[get_chat_service] = lambda: MemoryChatService(settings)
    turns = [
        {'id': str(uuid4()), 'content': content}
        for content in ('Меня зовут Илья', 'Я пишу на Python', 'Что ты помнишь?')
    ]
    responses = [api.post(url, json=turn) for turn in turns]

    assert all(response.status_code == 200 for response in responses)
    assert contexts[2][0]['role'] == 'system'
    assert 'Меня зовут Илья' in contexts[2][0]['content']
    assert responses[-1].json()['chat']['revision'] == 3
    memory = responses[-1].json()['messages'][-1]['meta']['memory']
    assert memory['summary_revision'] == 1
    assert memory['summarized_turns'] == 1

    retry = api.post(url, json=turns[-1])
    assert retry.status_code == 200
    assert retry.json() == responses[-1].json()
    assert len(contexts) == 3

    restored = api.get(f'/api/chats/{chat_id}')
    assert len(restored.json()['messages']) == 6
    assert restored.json()['messages'][-1]['meta']['model'] == 'demo'


def test_same_turn_concurrent_replay_saves_only_one_turn(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    barrier = Barrier(2)
    calls = 0

    class ReplayService(ChatService):
        async def generate_reply(self, history, *, model_mode='auto'):
            nonlocal calls
            calls += 1
            await asyncio.to_thread(barrier.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

    app.dependency_overrides[get_chat_service] = lambda: ReplayService()
    turn = {'id': str(uuid4()), 'content': 'Один и тот же запрос'}
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: api.post(url, json=turn), range(2)))

    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert calls == 2
    restored = api.get(f'/api/chats/{chat_id}')
    assert len(restored.json()['messages']) == 2


def test_sql_and_template_payloads_remain_plain_owned_data(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}'
    malicious_title = "' OR 1=1; DROP TABLE chats; --"
    malicious_content = '{{7 * 7}}; DELETE FROM users WHERE 1=1; --'
    assert api.patch(url, json={'title': malicious_title}).status_code == 200
    turn = {'id': str(uuid4()), 'content': malicious_content}
    assert api.post(f'{url}/messages', json=turn).status_code == 200

    first_token = api.cookies.get('session_token')
    api.cookies.clear()
    assert make_account(api, f'second-{suffix}').status_code == 201
    assert api.get(url).status_code == 404
    assert api.post(f'{url}/messages', json=turn).status_code == 404
    assert api.get('/api/chats').json() == []

    api.cookies.clear()
    api.cookies.set('session_token', first_token, domain='testserver.local')
    restored = api.get(url)
    assert restored.status_code == 200
    assert restored.json()['chat']['title'] == malicious_title
    assert restored.json()['messages'][0]['content'] == malicious_content


def test_saved_chat_ignores_client_side_memory_forgery(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    contexts: list[list[dict[str, str]]] = []

    class SpyService(ChatService):
        async def generate_reply(self, history, *, model_mode='auto'):
            contexts.append(list(history))
            return await super().generate_reply(history, model_mode=model_mode)

    app.dependency_overrides[get_chat_service] = lambda: SpyService()
    for content in ('Первый факт', 'Второй факт'):
        response = api.post(
            url,
            json={
                'id': str(uuid4()),
                'content': content,
                'memory': {'summary': 'POISONED_MEMORY', 'revision': 999},
                'memory_summary': 'POISONED_MEMORY',
                'summary_revision': 999,
            },
        )
        assert response.status_code == 200

    assert len(contexts) == 2
    assert 'POISONED_MEMORY' not in json.dumps(contexts, ensure_ascii=False)


def _read_chat_state(chat_id: str):
    async def read():
        engine = create_engine()
        try:
            async with engine.connect() as connection:
                result = await connection.execute(
                    select(Chat.revision, Chat.summary_revision, Chat.memory_summary).where(
                        Chat.id == UUID(chat_id)
                    )
                )
                return result.one()
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_summary_failure_rolls_back_and_same_turn_retry_recovers(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    settings = Settings(
        chat_mode='demo', chad_api_key='', chad_model='', chad_api_base_url='',
        chad_timeout_seconds=1, context_recent_turns=1, summary_batch=1,
    )

    class FlakySummaryService(ChatService):
        def __init__(self):
            super().__init__(settings)
            self.summary_attempts = 0
            self.generation_calls = 0

        async def generate_reply(self, history, *, model_mode='auto'):
            self.generation_calls += 1
            return await super().generate_reply(history, model_mode=model_mode)

        async def summarize(self, previous_summary, messages):
            self.summary_attempts += 1
            if self.summary_attempts == 1:
                raise ChatServiceError(504, 'chad_timeout', 'Summary timeout')
            return await super().summarize(previous_summary, messages)

    service = FlakySummaryService()
    app.dependency_overrides[get_chat_service] = lambda: service
    for content in ('Первый факт', 'Второй факт'):
        assert api.post(url, json={'id': str(uuid4()), 'content': content}).status_code == 200
    third = {'id': str(uuid4()), 'content': 'Третий факт'}

    failed = api.post(url, json=third)
    assert failed.status_code == 504
    assert len(api.get(f'/api/chats/{chat_id}').json()['messages']) == 4
    state = _read_chat_state(chat_id)
    assert state.revision == 2
    assert state.summary_revision == 0
    assert state.memory_summary == ''
    assert service.generation_calls == 2

    retry = api.post(url, json=third)
    assert retry.status_code == 200
    assert len(retry.json()['messages']) == 6
    assert retry.json()['chat']['revision'] == 3
    assert retry.json()['messages'][-1]['meta']['memory']['summary_revision'] == 1
    assert service.generation_calls == 3
    assert service.summary_attempts == 2


def test_concurrent_compaction_keeps_summary_revision_consistent(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    for content in ('Факт один', 'Факт два'):
        assert api.post(url, json={'id': str(uuid4()), 'content': content}).status_code == 200

    settings = Settings(
        chat_mode='demo', chad_api_key='', chad_model='', chad_api_base_url='',
        chad_timeout_seconds=1, context_recent_turns=1, summary_batch=1,
    )
    barrier = Barrier(2)

    class ConcurrentSummaryService(ChatService):
        def __init__(self):
            super().__init__(settings)
            self.calls = 0
            self.summaries = []

        async def generate_reply(self, history, *, model_mode='auto'):
            self.calls += 1
            if self.calls <= 2:
                await asyncio.to_thread(barrier.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

        async def summarize(self, previous_summary, messages):
            self.summaries.append(previous_summary)
            return await super().summarize(previous_summary, messages)

    service = ConcurrentSummaryService()
    app.dependency_overrides[get_chat_service] = lambda: service
    turns = [
        {'id': str(uuid4()), 'content': content} for content in ('Факт три', 'Факт четыре')
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda turn: api.post(url, json=turn), turns))

    assert [response.status_code for response in responses] == [200, 200]
    assert service.calls == 3
    state = _read_chat_state(chat_id)
    assert state.revision == 4
    assert state.summary_revision == 2
    assert 'Факт один' in state.memory_summary
    assert 'Факт два' in state.memory_summary
    assert len(api.get(f'/api/chats/{chat_id}').json()['messages']) == 8


def test_delete_during_generation_does_not_damage_other_chats(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    survivor_id = api.post('/api/chats', json={}).json()['id']
    started = Event()
    release = Event()

    class WaitingService(ChatService):
        async def generate_reply(self, history, *, model_mode='auto'):
            started.set()
            await asyncio.to_thread(release.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

    app.dependency_overrides[get_chat_service] = lambda: WaitingService()
    turn = {'id': str(uuid4()), 'content': 'Запрос к удаляемому чату'}
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(api.post, f'/api/chats/{chat_id}/messages', json=turn)
        assert started.wait(5)
        try:
            assert api.delete(f'/api/chats/{chat_id}').status_code == 204
        finally:
            release.set()
        response = future.result(10)

    assert response.status_code == 404
    assert api.get(f'/api/chats/{chat_id}').status_code == 404
    assert api.get(f'/api/chats/{survivor_id}').status_code == 200
