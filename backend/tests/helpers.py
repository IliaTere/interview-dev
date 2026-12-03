import asyncio
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Executable

from db import create_engine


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
