import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import Executable, insert, update

from config import Settings
from controllers.chat import get_chat_service
from db import create_engine
from integrations.chad import ChadClient
from main import app
from models import Chat, ChatTurn
from services.chat import ChatService


def run_sql(statement: Executable) -> list[Any]:
    """Execute one statement in its own transaction, outside the application's pool."""

    async def execute() -> list[Any]:
        engine = create_engine()
        try:
            async with engine.begin() as connection:
                result = await connection.execute(statement)
                return list(result) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(execute())


def make_account(client: TestClient, email: str):
    return client.post(
        '/api/auth/register',
        json={'email': email, 'password': 'test-password', 'display_name': 'Interview Test'},
    )


def open_chat(client: TestClient, suffix: str) -> str:
    """Register the first test user and return the ID of a new empty chat."""
    assert make_account(client, f'first-{suffix}').status_code == 201
    return client.post('/api/chats', json={}).json()['id']


def add_turns(chat_id: str, count: int, tokens: int) -> None:
    """Fill an empty chat with turns of `tokens` estimated tokens each."""
    run_sql(
        insert(ChatTurn).values(
            [
                {
                    'chat_id': UUID(chat_id),
                    'id': uuid4(),
                    'position': position,
                    'user_content': 'в' * tokens,
                    'assistant_content': 'о' * tokens,
                }
                for position in range(1, count + 1)
            ]
        )
    )
    run_sql(update(Chat).where(Chat.id == UUID(chat_id)).values(revision=count))


def use_service(service: ChatService) -> None:
    app.dependency_overrides[get_chat_service] = lambda: service


def chad_service(handler: Callable[[httpx.Request], Any], **overrides: Any) -> ChatService:
    """Real service in `chad` mode whose HTTP calls are answered by `handler`."""
    defaults = {
        'chat_mode': 'chad',
        'chad_api_key': 'sk-chad-secret-test',
        'chad_model': 'gpt-6.2-sol',
        'chad_api_base_url': 'https://ask.chadgpt.ru/api/v1',
        'chad_timeout_seconds': 10.0,
    }
    settings = Settings(**{**defaults, **overrides})
    client = ChadClient(
        api_key=settings.chad_api_key,
        base_url=settings.chad_api_base_url,
        transport=httpx.MockTransport(handler),
    )
    return ChatService(settings=settings, chad_client=client)


def completion(content: str, usage: dict[str, Any] | None = None) -> httpx.Response:
    message = {'role': 'assistant', 'content': content}
    return httpx.Response(200, json={'choices': [{'index': 0, 'message': message}], 'usage': usage})
