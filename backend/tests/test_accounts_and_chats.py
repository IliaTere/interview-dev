import asyncio
import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from controllers.chat import get_chat_service
from db import create_engine
from integrations.chad import ChadCompletion, ChadModelError, ChadTimeoutError, ChadUnavailableError
from main import app
from models import Chat, ChatTurn, ModelCall, User
from services.call_metrics import CallRecord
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
    messages = api.get(url).json()['messages']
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


def test_concurrent_turn_is_rejected_before_model_and_can_retry(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    started = Event()
    release = Event()

    class ConcurrentChatService(ChatService):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def generate_reply(self, history, *, model_mode='auto', **_):
            self.calls += 1
            started.set()
            await asyncio.to_thread(release.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

    service = ConcurrentChatService()
    app.dependency_overrides[get_chat_service] = lambda: service
    turns = [{'id': str(uuid4()), 'content': content} for content in ('Первый', 'Второй')]
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(api.post, url, json=turns[0])
        assert started.wait(5)
        second = api.post(url, json=turns[1])
        assert second.status_code == 409
        assert second.json()['code'] == 'chat_busy'
        release.set()
        assert first.result().status_code == 200
    assert service.calls == 1
    retry = api.post(url, json=turns[1])
    assert retry.status_code == 200
    assert service.calls == 2
    restored = api.get(f'/api/chats/{chat_id}')
    assert len(restored.json()['messages']) == 4


def test_saved_chat_applies_sliding_window_while_keeping_full_history(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'

    seen_contexts: list[list[dict[str, str]]] = []

    class SpyChatService(ChatService):
        async def generate_reply(
            self, history: list[dict[str, str]], *, model_mode='auto', **_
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
    assert [response.json()['position'] for response in (r1, r2, r3, r4)] == [1, 2, 3, 4]
    assert [message['role'] for message in r4.json()['messages']] == ['user', 'assistant']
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
        async def generate_reply(self, history, *, model_mode='auto', **_):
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
    started = Event()
    release = Event()

    class ReplayService(ChatService):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def generate_reply(self, history, *, model_mode='auto', **_):
            self.calls += 1
            started.set()
            await asyncio.to_thread(release.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

    service = ReplayService()
    app.dependency_overrides[get_chat_service] = lambda: service
    turn = {'id': str(uuid4()), 'content': 'Один и тот же запрос'}
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(api.post, url, json=turn)
        assert started.wait(5)
        duplicate = api.post(url, json=turn)
        assert duplicate.status_code == 409
        assert duplicate.json()['code'] == 'chat_busy'
        release.set()
        saved = first.result()
        assert saved.status_code == 200

    repeated = api.post(url, json=turn)
    assert repeated.status_code == 200
    assert repeated.json() == saved.json()
    assert service.calls == 1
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
        async def generate_reply(self, history, *, model_mode='auto', **_):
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
                    select(
                        Chat.revision,
                        Chat.summary_revision,
                        Chat.memory_summary,
                        Chat.pending_turn_id,
                        Chat.pending_until,
                        Chat.summary_retry_revision,
                    ).where(Chat.id == UUID(chat_id))
                )
                return result.one()
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_summary_failure_preserves_reply_and_recovers_later(client):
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

    class FlakySummaryService(ChatService):
        def __init__(self):
            super().__init__(settings)
            self.summary_attempts = 0
            self.generation_calls = 0

        async def generate_reply(self, history, *, model_mode='auto', **_):
            self.generation_calls += 1
            return await super().generate_reply(history, model_mode=model_mode)

        async def summarize(self, previous_summary, messages, **_):
            self.summary_attempts += 1
            if self.summary_attempts == 1:
                raise ChatServiceError(504, 'chad_timeout', 'Summary timeout')
            return await super().summarize(previous_summary, messages)

    service = FlakySummaryService()
    app.dependency_overrides[get_chat_service] = lambda: service
    for content in ('Первый факт', 'Второй факт'):
        assert api.post(url, json={'id': str(uuid4()), 'content': content}).status_code == 200
    third = {'id': str(uuid4()), 'content': 'Третий факт'}

    degraded = api.post(url, json=third)
    assert degraded.status_code == 200
    assert len(degraded.json()['messages']) == 2
    state = _read_chat_state(chat_id)
    assert state.revision == 3
    assert state.summary_revision == 0
    assert state.memory_summary == ''
    assert service.generation_calls == 3

    retry = api.post(url, json=third)
    assert retry.status_code == 200
    assert retry.json() == degraded.json()
    assert service.generation_calls == 3
    assert service.summary_attempts == 1

    async def allow_summary_retry():
        engine = create_engine()
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    update(Chat).where(Chat.id == UUID(chat_id)).values(summary_retry_revision=3)
                )
        finally:
            await engine.dispose()

    asyncio.run(allow_summary_retry())
    recovered = api.post(url, json={'id': str(uuid4()), 'content': 'Четвёртый факт'})
    assert recovered.status_code == 200
    assert recovered.json()['position'] == 4
    assert recovered.json()['messages'][-1]['meta']['memory']['summary_revision'] == 2
    state = _read_chat_state(chat_id)
    assert state.summary_revision == 2
    assert 'Первый факт' in state.memory_summary
    assert service.summary_attempts == 2
    assert len(api.get(f'/api/chats/{chat_id}').json()['messages']) == 8


def test_concurrent_compaction_is_serialized_by_lease(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    for content in ('Факт один', 'Факт два'):
        assert api.post(url, json={'id': str(uuid4()), 'content': content}).status_code == 200

    settings = Settings(
        chat_mode='demo',
        chad_api_key='',
        chad_model='',
        chad_api_base_url='',
        chad_timeout_seconds=1,
        context_recent_turns=1,
        summary_batch=1,
    )
    started = Event()
    release = Event()

    class ConcurrentSummaryService(ChatService):
        def __init__(self):
            super().__init__(settings)
            self.calls = 0
            self.summaries = []

        async def generate_reply(self, history, *, model_mode='auto', **_):
            self.calls += 1
            started.set()
            await asyncio.to_thread(release.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

        async def summarize(self, previous_summary, messages, **_):
            self.summaries.append(previous_summary)
            return await super().summarize(previous_summary, messages)

    service = ConcurrentSummaryService()
    app.dependency_overrides[get_chat_service] = lambda: service
    turns = [{'id': str(uuid4()), 'content': content} for content in ('Факт три', 'Факт четыре')]
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(api.post, url, json=turns[0])
        assert started.wait(5)
        second = api.post(url, json=turns[1])
        assert second.status_code == 409
        assert second.json()['code'] == 'chat_busy'
        release.set()
        assert first.result().status_code == 200
    retry = api.post(url, json=turns[1])
    assert retry.status_code == 200
    assert service.calls == 2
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
        async def generate_reply(self, history, *, model_mode='auto', **_):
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


def _read_model_calls(chat_id: str) -> list[ModelCall]:
    async def read():
        engine = create_engine()
        try:
            async with AsyncSession(engine) as session:
                rows = await session.scalars(
                    select(ModelCall).where(ModelCall.chat_id == UUID(chat_id))
                )
                return list(rows.all())
        finally:
            await engine.dispose()

    return asyncio.run(read())


def _read_turn(chat_id: str, turn_id: str) -> ChatTurn | None:
    async def read():
        engine = create_engine()
        try:
            async with AsyncSession(engine) as session:
                return await session.get(ChatTurn, (UUID(chat_id), UUID(turn_id)))
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_expired_turn_cannot_overwrite_a_newer_turn(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    first_started = Event()
    release_first = Event()
    second_started = Event()
    release_second = Event()

    class LeaseService(ChatService):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def generate_reply(self, history, *, model_mode='auto', **_):
            self.calls += 1
            if self.calls == 1:
                first_started.set()
                assert await asyncio.to_thread(release_first.wait, 5)
            else:
                second_started.set()
                assert await asyncio.to_thread(release_second.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

    service = LeaseService()
    app.dependency_overrides[get_chat_service] = lambda: service
    stale_turn = {'id': str(uuid4()), 'content': 'Устаревший запрос'}
    new_turn = {'id': str(uuid4()), 'content': 'Новый запрос'}

    async def expire_lease():
        engine = create_engine()
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    update(Chat)
                    .where(Chat.id == UUID(chat_id), Chat.pending_turn_id == UUID(stale_turn['id']))
                    .values(pending_until=datetime.now(UTC) - timedelta(seconds=1))
                )
        finally:
            await engine.dispose()

    with ThreadPoolExecutor(max_workers=2) as executor:
        stale = executor.submit(api.post, url, json=stale_turn)
        assert first_started.wait(5)
        asyncio.run(expire_lease())
        new = executor.submit(api.post, url, json=new_turn)
        assert second_started.wait(5)
        release_first.set()
        stale_response = stale.result(10)
        assert stale_response.status_code == 409
        assert stale_response.json()['code'] == 'chat_changed'
        release_second.set()
        assert new.result(10).status_code == 200

    messages = api.get(f'/api/chats/{chat_id}').json()['messages']
    assert [message['content'] for message in messages if message['role'] == 'user'] == [
        'Новый запрос'
    ]
    state = _read_chat_state(chat_id)
    assert state.revision == 1
    assert state.pending_turn_id is None
    assert state.pending_until is None


def test_expired_turn_is_rejected_even_without_a_replacement(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'
    started = Event()
    release = Event()

    class LateService(ChatService):
        async def generate_reply(self, history, *, model_mode='auto', **_):
            started.set()
            assert await asyncio.to_thread(release.wait, 5)
            return await super().generate_reply(history, model_mode=model_mode)

    app.dependency_overrides[get_chat_service] = lambda: LateService()
    turn = {'id': str(uuid4()), 'content': 'Слишком поздний ответ'}
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(api.post, url, json=turn)
        assert started.wait(5)

        async def expire_lease():
            engine = create_engine()
            try:
                async with engine.begin() as connection:
                    await connection.execute(
                        update(Chat)
                        .where(Chat.id == UUID(chat_id))
                        .values(pending_until=datetime.now(UTC) - timedelta(seconds=1))
                    )
            finally:
                await engine.dispose()

        asyncio.run(expire_lease())
        release.set()
        response = future.result(10)

    assert response.status_code == 409
    assert response.json()['code'] == 'chat_changed'
    assert api.get(f'/api/chats/{chat_id}').json()['messages'] == []
    retry = api.post(url, json=turn)
    assert retry.status_code == 200
    assert retry.json()['position'] == 1


def test_model_fallback_and_usage_are_recorded_without_dialogue_text(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']

    class FallbackClient:
        def __init__(self):
            self.calls = []

        async def create_chat_completion(self, messages, *, model=None):
            self.calls.append(model)
            if model == 'gpt-4.1-mini':
                raise ChadTimeoutError('timed out')
            return ChadCompletion(
                content='Ответ резервной модели',
                model=model,
                latency_ms=11,
                prompt_tokens=10,
                cached_tokens=2,
                completion_tokens=4,
            )

    chad = FallbackClient()
    settings = Settings(
        chat_mode='chad',
        chad_api_key='test-key',
        chad_model='gpt-6.2-sol',
        chad_api_base_url='',
        chad_timeout_seconds=1,
        chad_control_percent=0,
    )
    app.dependency_overrides[get_chat_service] = lambda: ChatService(settings, chad)
    turn = {'id': str(uuid4()), 'content': 'Привет'}
    response = api.post(f'/api/chats/{chat_id}/messages', json=turn)

    assert response.status_code == 200
    assert chad.calls == ['gpt-4.1-mini', 'gpt-6.2-sol']
    meta = response.json()['messages'][-1]['meta']
    assert meta['model'] == 'gpt-6.2-sol'
    assert meta['is_fallback'] is True
    assert meta['prompt_tokens'] == 10
    assert meta['completion_tokens'] == 4
    stored = _read_turn(chat_id, turn['id'])
    assert stored is not None
    assert stored.answer_model == 'gpt-6.2-sol'
    assert stored.route_reason == 'simple_request'
    assert stored.is_fallback is True
    assert stored.experiment_group == 'router'

    calls = _read_model_calls(chat_id)
    assert len(calls) == 2
    assert {call.status for call in calls} == {'timeout', 'ok'}
    assert len({call.attempt_id for call in calls}) == 1
    assert all(call.purpose == 'answer' for call in calls)
    assert all(call.experiment_group == 'router' for call in calls)
    assert all(call.turn_id == UUID(turn['id']) for call in calls)
    successful = next(call for call in calls if call.status == 'ok')
    assert successful.cached_tokens == 2
    assert successful.cost_rub == Decimal('0.007643')
    assert successful.latency_ms == 11
    assert not {'messages', 'user_content', 'assistant_content'} & set(
        ModelCall.__table__.columns.keys()
    )


def test_control_group_does_not_use_fallback():
    class FailingClient:
        def __init__(self):
            self.calls = []

        async def create_chat_completion(self, messages, *, model=None):
            self.calls.append(model)
            raise ChadModelError('unavailable')

    chad = FailingClient()
    service = ChatService(
        Settings(
            chat_mode='chad',
            chad_api_key='test-key',
            chad_model='gpt-6.2-sol',
            chad_api_base_url='',
            chad_timeout_seconds=1,
            chad_control_percent=100,
        ),
        chad,
    )
    records = []
    owner_id = uuid4()

    async def exercise():
        with pytest.raises(ChatServiceError) as error:
            await service.generate_reply(
                [{'role': 'user', 'content': 'Привет'}],
                experiment_group=service.group_for(owner_id),
                on_call=records.append,
            )
        return error.value

    error = asyncio.run(exercise())
    assert error.status_code == 502
    assert error.code == 'chad_model_error'
    assert chad.calls == ['gpt-6.2-sol']
    assert len(records) == 1
    assert records[0].status == 'model'
    assert records[0].cost_rub is None


async def test_call_record_uses_fresh_timestamps():
    first = CallRecord(purpose='answer', model='test', status='ok', latency_ms=1)
    await asyncio.sleep(0.001)
    second = CallRecord(purpose='answer', model='test', status='ok', latency_ms=1)
    assert second.created_at > first.created_at


def test_summary_is_saved_when_the_answer_fails_and_metrics_survive_retry(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    url = f'/api/chats/{chat_id}/messages'

    class FlakyAnswerClient:
        def __init__(self):
            self.calls = []
            self.answers = 0

        async def create_chat_completion(self, messages, *, model=None):
            self.calls.append(model)
            is_summary = messages[0]['role'] == 'system' and messages[0]['content'].startswith(
                'Ты ведёшь'
            )
            if is_summary:
                return ChadCompletion('Сводка: первый факт', model, 5, 8, 2, 2)
            self.answers += 1
            if self.answers == 3:
                raise ChadUnavailableError('temporary')
            return ChadCompletion(f'Основной ответ {self.answers}', model, 7, 20, 4)

    chad = FlakyAnswerClient()
    settings = Settings(
        chat_mode='chad',
        chad_api_key='test-key',
        chad_model='gpt-6.2-sol',
        chad_api_base_url='',
        chad_timeout_seconds=1,
        context_recent_turns=1,
        summary_batch=1,
        chad_control_percent=0,
    )
    app.dependency_overrides[get_chat_service] = lambda: ChatService(settings, chad)
    first = {'id': str(uuid4()), 'content': 'Первый факт', 'model_mode': 'default'}
    second = {'id': str(uuid4()), 'content': 'Второй факт', 'model_mode': 'default'}
    for turn in (first, second):
        assert api.post(url, json=turn).status_code == 200
    third = {'id': str(uuid4()), 'content': 'Третий факт', 'model_mode': 'default'}

    failed = api.post(url, json=third)
    assert failed.status_code == 503
    assert len(api.get(f'/api/chats/{chat_id}').json()['messages']) == 4
    state = _read_chat_state(chat_id)
    assert state.revision == 2
    assert state.summary_revision == 1
    assert state.memory_summary == 'Сводка: первый факт'

    retry = api.post(url, json=third)
    assert retry.status_code == 200
    assert retry.json()['chat']['revision'] == 3
    assert retry.json()['messages'][-1]['meta']['memory']['summary_revision'] == 1
    assert chad.calls == [
        'gpt-6.2-sol',
        'gpt-6.2-sol',
        'gpt-4.1-mini',
        'gpt-6.2-sol',
        'gpt-6.2-sol',
    ]

    calls = _read_model_calls(chat_id)
    summary = next(call for call in calls if call.purpose == 'summary')
    failed_answer = next(call for call in calls if call.status == 'unavailable')
    assert summary.status == 'ok'
    assert summary.model == 'gpt-4.1-mini'
    assert summary.prompt_tokens == 8
    assert summary.cached_tokens == 2
    assert summary.completion_tokens == 2
    assert summary.attempt_id == failed_answer.attempt_id
    assert len({call.attempt_id for call in calls}) == 4


def test_rating_round_trip_validation_and_owner_isolation(client):
    api, suffix = client
    assert make_account(api, f'first-{suffix}').status_code == 201
    chat_id = api.post('/api/chats', json={}).json()['id']
    chat_url = f'/api/chats/{chat_id}'
    sent = api.post(f'{chat_url}/messages', json={'id': str(uuid4()), 'content': 'Оцени ответ'})
    assistant = sent.json()['messages'][-1]
    rating_url = f'{chat_url}/turns/{assistant["turn_id"]}/rating'

    assert api.put(rating_url, json={'rating': 1}).status_code == 204
    assert api.get(chat_url).json()['messages'][-1]['rating'] == 1
    assert api.put(rating_url, json={'rating': -1}).status_code == 204
    assert api.get(chat_url).json()['messages'][-1]['rating'] == -1
    assert api.put(rating_url, json={'rating': 0}).status_code == 422
    assert api.put(rating_url, json={}).status_code == 422
    assert api.put(f'{chat_url}/turns/{uuid4()}/rating', json={'rating': 1}).status_code == 404

    owner_token = api.cookies.get('session_token')
    api.cookies.clear()
    assert make_account(api, f'second-{suffix}').status_code == 201
    assert api.put(rating_url, json={'rating': 1}).status_code == 404

    api.cookies.clear()
    api.cookies.set('session_token', owner_token, domain='testserver.local')
    assert api.get(chat_url).json()['messages'][-1]['rating'] == -1
    assert api.put(rating_url, json={'rating': None}).status_code == 204
    assert api.get(chat_url).json()['messages'][-1]['rating'] is None
