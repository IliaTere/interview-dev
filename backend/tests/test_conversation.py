import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from helpers import open_chat, run_sql
from sqlalchemy import select, update

from controllers.chat import get_chat_service
from main import app
from models import Chat, ChatTurn
from services.chat import ChatService, ChatServiceError


class BlockingService(ChatService):
    """Answer only after the test allows it, so the test can act while the model is busy."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    async def generate_reply(self, context: list[dict[str, str]]) -> str:
        self.calls += 1
        self.entered.set()
        await asyncio.to_thread(self.release.wait, 5)
        return 'Ответ'


def use_service(service: ChatService) -> None:
    app.dependency_overrides[get_chat_service] = lambda: service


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
        async def generate_reply(self, context: list[dict[str, str]]) -> str:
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
