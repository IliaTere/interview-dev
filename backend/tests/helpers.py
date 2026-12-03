import asyncio
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import Executable, insert, update

from db import create_engine
from models import Chat, ChatTurn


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
