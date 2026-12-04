import logging
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from helpers import add_turns, chad_service, completion, open_chat, run_sql, use_service
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from models import ChatTurn, ModelCall

USAGE = {
    'prompt_tokens': 1500,
    'completion_tokens': 500,
    'prompt_tokens_details': {'cached_tokens': 1000},
}


def calls(chat_id: str) -> list:
    return run_sql(
        select(ModelCall.__table__)
        .where(ModelCall.chat_id == UUID(chat_id))
        .order_by(ModelCall.created_at)
    )


def test_success_records_tokens_cost_and_model(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    use_service(chad_service(lambda _: completion('Ответ', usage=USAGE)))
    turn_id = str(uuid4())

    response = api.post(f'/api/chats/{chat_id}/messages', json={'id': turn_id, 'content': 'Вопрос'})

    assert response.status_code == 200, response.text
    [call] = calls(chat_id)
    assert (call.purpose, call.status, call.model) == ('answer', 'ok', 'gpt-6.2-sol')
    assert (call.prompt_tokens, call.cached_tokens, call.completion_tokens) == (1500, 1000, 500)
    assert call.cost_rub == Decimal('0.8296')
    assert call.turn_id == UUID(turn_id)
    [turn] = run_sql(select(ChatTurn.__table__).where(ChatTurn.chat_id == UUID(chat_id)))
    assert turn.answer_model == 'gpt-6.2-sol'
    assert turn.created_at is not None


def test_failed_request_is_recorded_and_retry_gets_new_attempt(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    url = f'/api/chats/{chat_id}/messages'
    turn = {'id': str(uuid4()), 'content': 'Вопрос'}

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout('timed out', request=request)

    use_service(chad_service(timeout))
    assert api.post(url, json=turn).status_code == 504

    [failed] = calls(chat_id)
    assert (failed.status, failed.prompt_tokens, failed.cost_rub) == ('timeout', None, None)
    assert run_sql(select(ChatTurn.id).where(ChatTurn.chat_id == UUID(chat_id))) == []

    use_service(chad_service(lambda _: completion('Ответ')))
    assert api.post(url, json=turn).status_code == 200

    first, second = calls(chat_id)
    assert first.turn_id == second.turn_id
    assert first.attempt_id != second.attempt_id


def test_empty_paid_answer_keeps_usage(client):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    use_service(chad_service(lambda _: completion('', usage=USAGE)))

    response = api.post(
        f'/api/chats/{chat_id}/messages', json={'id': str(uuid4()), 'content': 'Вопрос'}
    )

    assert response.status_code == 503
    [call] = calls(chat_id)
    assert (call.status, call.completion_tokens) == ('unavailable', 500)
    assert call.cost_rub == Decimal('0.8296')


def test_recorder_failure_does_not_break_answer(client, monkeypatch, caplog):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    use_service(chad_service(lambda _: completion('Ответ')))
    original = AsyncSession.add_all

    def broken(self, instances):
        instances = list(instances)
        if any(isinstance(item, ModelCall) for item in instances):
            raise SQLAlchemyError('metrics table is broken')
        original(self, instances)

    monkeypatch.setattr(AsyncSession, 'add_all', broken)

    response = api.post(
        f'/api/chats/{chat_id}/messages', json={'id': str(uuid4()), 'content': 'Вопрос'}
    )

    assert response.status_code == 200
    assert 'Failed to record model calls' in caplog.text


def test_logs_have_no_message_text_or_key(
    guest_client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    use_service(chad_service(lambda _: completion('СЕКРЕТНЫЙ ОТВЕТ', usage=USAGE)))

    guest_client.post(
        '/api/chat', json={'messages': [{'role': 'user', 'content': 'СЕКРЕТНЫЙ ВОПРОС'}]}
    )

    assert 'purpose=answer model=gpt-6.2-sol status=ok' in caplog.text
    assert 'СЕКРЕТНЫЙ' not in caplog.text
    assert 'sk-chad-secret-test' not in caplog.text


def test_summary_call_is_dated_before_the_answer_that_used_it(client):
    """docs/metrics.sql compares these times to split ratings by the first summary."""
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=7, tokens=2000)
    use_service(chad_service(lambda _: completion('Текст', usage=USAGE)))
    turn_id = str(uuid4())

    response = api.post(f'/api/chats/{chat_id}/messages', json={'id': turn_id, 'content': 'Вопрос'})

    assert response.status_code == 200, response.text
    summary, answer = calls(chat_id)
    [(answered_at,)] = run_sql(select(ChatTurn.created_at).where(ChatTurn.id == UUID(turn_id)))
    assert (summary.purpose, answer.purpose) == ('summary', 'answer')
    assert summary.created_at < answer.created_at <= answered_at
