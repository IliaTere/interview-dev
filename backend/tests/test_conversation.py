import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from helpers import add_turns, open_chat, run_sql, use_service
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db import create_engine
from models import Chat, ChatTurn
from services.chat import ChatService, ChatServiceError, Reply
from services.chat_storage import ChatStorage
from services.memory import SUMMARY_RETRY_TURNS, TAIL_LIMIT, Turn, estimate_tokens, turn_tokens


class BlockingService(ChatService):
    """Answer only after the test allows it, so the test can act while the model is busy."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    async def generate_reply(self, context: list[dict[str, str]], **_) -> Reply:
        self.calls += 1
        self.entered.set()
        await asyncio.to_thread(self.release.wait, 5)
        return Reply('Ответ', 'test-model', 'disabled')


def new_turn(content: str) -> dict[str, str]:
    return {'id': str(uuid4()), 'content': content}


@contextmanager
def answering(api, url: str, turn: dict[str, str]) -> Iterator[tuple[BlockingService, Future]]:
    """Send a turn in the background and yield once the model has started answering it."""
    service = BlockingService()
    use_service(service)
    with ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(api.post, url, json=turn)
        try:
            assert service.entered.wait(5)
            yield service, response
        finally:
            service.release.set()


def test_second_message_is_rejected_before_model_call(client):
    api, suffix = client
    url = f'/api/chats/{open_chat(api, suffix)}/messages'

    with answering(api, url, new_turn('Первый')) as (service, first):
        second = api.post(url, json=new_turn('Второй'))

    assert second.status_code == 409
    assert second.json()['code'] == 'chat_busy'
    assert first.result().status_code == 200
    assert service.calls == 1


def test_same_turn_in_flight_is_not_paid_twice(client):
    api, suffix = client
    url = f'/api/chats/{open_chat(api, suffix)}/messages'
    turn = new_turn('Вопрос')

    with answering(api, url, turn) as (service, first):
        duplicate = api.post(url, json=turn)

    assert duplicate.status_code == 409
    assert duplicate.json()['code'] == 'chat_busy'
    saved = first.result()
    assert saved.status_code == 200
    repeated = api.post(url, json=turn)
    assert repeated.status_code == 200
    assert repeated.json() == saved.json()
    assert service.calls == 1


def test_chat_is_readable_while_model_answers(client):
    api, suffix = client
    chat_url = f'/api/chats/{open_chat(api, suffix)}'

    with answering(api, f'{chat_url}/messages', new_turn('Вопрос')):
        detail = api.get(chat_url)

    assert detail.status_code == 200
    assert detail.json()['messages'] == []


def test_failed_reply_releases_chat(client):
    api, suffix = client
    url = f'/api/chats/{open_chat(api, suffix)}/messages'

    class FailingService(ChatService):
        async def generate_reply(self, context: list[dict[str, str]], **_) -> Reply:
            raise ChatServiceError(503, 'chad_unavailable', 'Попробуйте ещё раз.')

    use_service(FailingService())
    assert api.post(url, json=new_turn('Первый')).status_code == 503

    use_service(ChatService())
    assert api.post(url, json=new_turn('Второй')).status_code == 200


def test_expired_lease_does_not_block_and_late_answer_loses(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    url = f'/api/chats/{chat_id}/messages'

    with answering(api, url, new_turn('Первый')) as (_, first):
        run_sql(
            update(Chat)
            .where(Chat.id == UUID(chat_id))
            .values(pending_until=datetime.now(UTC) - timedelta(seconds=1))
        )
        use_service(ChatService())
        second = api.post(url, json=new_turn('Второй'))

    assert second.status_code == 200
    assert first.result().status_code == 409
    assert first.result().json()['code'] == 'chat_changed'
    assert len(api.get(f'/api/chats/{chat_id}').json()['messages']) == 2


def test_chat_deleted_during_reply_returns_404(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)

    with answering(api, f'/api/chats/{chat_id}/messages', new_turn('Вопрос')) as (_, first):
        assert api.delete(f'/api/chats/{chat_id}').status_code == 204

    assert first.result().status_code == 404
    assert first.result().json()['code'] == 'chat_not_found'
    assert run_sql(select(ChatTurn.id).where(ChatTurn.chat_id == UUID(chat_id))) == []


def test_send_returns_only_new_turn(client):
    api, suffix = client
    chat_url = f'/api/chats/{open_chat(api, suffix)}'
    api.post(f'{chat_url}/messages', json=new_turn('Первый'))

    second = api.post(f'{chat_url}/messages', json=new_turn('Второй')).json()

    assert second['position'] == 2
    assert [message['role'] for message in second['messages']] == ['user', 'assistant']
    assert second['messages'][0]['content'] == 'Второй'
    assert len(api.get(chat_url).json()['messages']) == 4


class SpyService(ChatService):
    """Record what the model would see; `summary=None` imitates a failed summary."""

    def __init__(self, summary: str | None = 'Сводка: зовут Илья') -> None:
        super().__init__()
        self.summary = summary
        self.summarized: list[list[Turn]] = []
        self.contexts: list[list[dict[str, str]]] = []

    async def summarize(self, previous: str | None, turns: list[Turn], **_) -> str | None:
        self.summarized.append(turns)
        return self.summary

    async def generate_reply(self, context: list[dict[str, str]], **_) -> Reply:
        self.contexts.append(context)
        return Reply('Ответ', 'test-model', 'disabled')


def saved_summary(chat_id: str) -> tuple[str | None, int]:
    statement = select(Chat.summary, Chat.summary_until_position).where(Chat.id == UUID(chat_id))
    return tuple(run_sql(statement)[0])


def history_tokens(context: list[dict[str, str]]) -> int:
    history = [item for item in context[:-1] if item['role'] != 'system']
    return sum(estimate_tokens(item['content']) for item in history)


def test_long_chat_is_summarized_once_and_history_kept(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=7, tokens=2000)
    service = SpyService()
    use_service(service)
    url = f'/api/chats/{chat_id}'

    assert api.post(f'{url}/messages', json=new_turn('Первый')).status_code == 200

    assert [turn.position for turn in service.summarized[0]] == [1, 2, 3, 4, 5]
    assert saved_summary(chat_id) == ('Сводка: зовут Илья', 5)
    assert service.contexts[0][0]['role'] == 'system'
    assert history_tokens(service.contexts[0]) == 4000
    assert len(api.get(url).json()['messages']) == 16

    assert api.post(f'{url}/messages', json=new_turn('Второй')).status_code == 200

    assert len(service.summarized) == 1
    assert 'Сводка: зовут Илья' in service.contexts[1][0]['content']


def test_failed_summary_does_not_block_answer(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=7, tokens=2000)
    service = SpyService(summary=None)
    use_service(service)

    assert api.post(f'/api/chats/{chat_id}/messages', json=new_turn('Вопрос')).status_code == 200

    assert saved_summary(chat_id) == (None, 0)
    assert history_tokens(service.contexts[0]) == TAIL_LIMIT


def test_failed_summary_is_not_retried_on_every_message(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=7, tokens=2000)
    service = SpyService(summary=None)
    use_service(service)

    attempts = []
    for _ in range(SUMMARY_RETRY_TURNS + 1):
        response = api.post(f'/api/chats/{chat_id}/messages', json=new_turn('Вопрос'))
        assert response.status_code == 200
        attempts.append(len(service.summarized))

    assert attempts == [1] * SUMMARY_RETRY_TURNS + [2]
    assert all(history_tokens(context) <= TAIL_LIMIT for context in service.contexts)


def test_summary_survives_failed_answer(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=7, tokens=2000)

    class FailingAnswer(SpyService):
        async def generate_reply(self, context: list[dict[str, str]], **_) -> Reply:
            raise ChatServiceError(503, 'chad_unavailable', 'Попробуйте ещё раз.')

    use_service(FailingAnswer())

    assert api.post(f'/api/chats/{chat_id}/messages', json=new_turn('Вопрос')).status_code == 503
    assert saved_summary(chat_id) == ('Сводка: зовут Илья', 5)


def test_old_huge_chat_has_bounded_context(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=300, tokens=1000)
    service = SpyService()
    use_service(service)

    assert api.post(f'/api/chats/{chat_id}/messages', json=new_turn('Вопрос')).status_code == 200

    assert sum(turn_tokens(turn) for turn in service.summarized[0]) == 30_000
    assert history_tokens(service.contexts[0]) == TAIL_LIMIT


def test_stale_summary_is_not_saved(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)

    async def save() -> bool:
        engine = create_engine()
        try:
            async with AsyncSession(engine) as session:
                return await ChatStorage(session).save_summary(UUID(chat_id), 3, 5, 'Поздно')
        finally:
            await engine.dispose()

    assert asyncio.run(save()) is False
    assert saved_summary(chat_id) == (None, 0)
