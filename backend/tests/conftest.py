import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from helpers import run_sql
from sqlalchemy import delete

from main import app
from models import User


@pytest.fixture
def guest_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Application without a database."""
    monkeypatch.setenv('DATABASE_URL', '')
    app.dependency_overrides.clear()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, str]]:
    url = os.getenv('TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set TEST_DATABASE_URL to a migrated PostgreSQL test database.')
    monkeypatch.setenv('DATABASE_URL', url)
    monkeypatch.setenv('CHAT_MODE', 'demo')
    monkeypatch.setenv('SESSION_COOKIE_SECURE', '0')
    suffix = f'{uuid4().hex}@example.com'

    try:
        with TestClient(app) as test_client:
            yield test_client, suffix
    finally:
        app.dependency_overrides.clear()
        run_sql(delete(User).where(User.email.in_([f'first-{suffix}', f'second-{suffix}'])))
