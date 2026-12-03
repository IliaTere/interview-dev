import json
from uuid import UUID, uuid4

import httpx
import pytest
from helpers import add_turns, chad_service, completion, open_chat, run_sql, use_service
from sqlalchemy import select

from config import load_settings
from models import ChatTurn, ModelCall
from services.chat import ChatServiceError
from services.routing import (
    CLASSIFIER_PROMPT,
    classifier_messages,
    experiment_group,
    parse_complexity,
)

STRONG = 'gpt-6.2-sol'
FAST = 'claude-5.5-haiku'
USERS = [UUID(int=number) for number in range(2000)]


def question(content: str = 'Вопрос') -> list[dict[str, str]]:
    return [{'role': 'user', 'content': content}]


class FakeChad:
    """Answer the classifier and the models separately and remember who was called."""

    def __init__(self, verdict='SIMPLE', **answers) -> None:
        self.verdict = verdict
        self.answers = answers
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        is_classifier = body['messages'][0]['content'] == CLASSIFIER_PROMPT
        self.calls.append(('classify' if is_classifier else 'answer', body['model']))
        role = 'strong' if body['model'] == STRONG else 'fast'
        result = self.verdict if is_classifier else self.answers.get(role, f'Ответ {role}')
        if isinstance(result, Exception):
            raise result
        return completion(result) if isinstance(result, str) else result


def routed_service(chad: FakeChad, **overrides):
    return chad_service(chad, **{'chad_fast_model': FAST, **overrides})


# Groups


def test_group_is_stable_and_follows_percent():
    assert all(experiment_group(user, 0) == 'router' for user in USERS)
    assert all(experiment_group(user, 100) == 'control' for user in USERS)
    share = sum(experiment_group(user, 50) == 'control' for user in USERS) / len(USERS)
    assert 0.45 <= share <= 0.55


def test_shrinking_control_never_moves_users_into_it():
    small = {user for user in USERS if experiment_group(user, 10) == 'control'}
    large = {user for user in USERS if experiment_group(user, 50) == 'control'}
    assert small
    assert small < large


# Classifier


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('SIMPLE', 'simple'),
        (' SIMPLE\n', 'simple'),
        ('COMPLEX', 'complex'),
        ('SIMPLE.', None),
        ('simple', None),
        ('SIMPLE или COMPLEX', None),
        ('', None),
    ],
)
def test_only_exact_verdict_is_accepted(text, expected):
    assert parse_complexity(text) == expected


def test_classifier_sees_current_message_and_start_of_last_turn_only():
    context = [
        {'role': 'system', 'content': 'СВОДКА'},
        {'role': 'user', 'content': 'СТАРЫЙ вопрос'},
        {'role': 'assistant', 'content': 'СТАРЫЙ ответ'},
        {'role': 'user', 'content': 'П' * 600},
        {'role': 'assistant', 'content': 'О' * 600},
        {'role': 'user', 'content': 'Т' * 1500},
    ]

    system, data = classifier_messages(context)

    assert system == {'role': 'system', 'content': CLASSIFIER_PROMPT}
    assert json.loads(data['content']) == {
        'previous_question': 'П' * 500,
        'previous_answer': 'О' * 500,
        'request': 'Т' * 1500,
    }


def test_classifier_works_without_previous_turn():
    _, data = classifier_messages(question())
    assert json.loads(data['content'])['request'] == 'Вопрос'


# Choice of the model


@pytest.mark.parametrize(
    ('verdict', 'overrides', 'group', 'content', 'model', 'reason', 'purposes'),
    [
        ('SIMPLE', {'chad_fast_model': ''}, 'router', 'Вопрос', STRONG, 'disabled', ['answer']),
        ('SIMPLE', {}, 'control', 'Вопрос', STRONG, 'control', ['answer']),
        ('SIMPLE', {'chad_control_percent': 100}, None, 'Вопрос', STRONG, 'control', ['answer']),
        ('SIMPLE', {}, 'router', 'т' * 2001, STRONG, 'long_input', ['answer']),
        ('SIMPLE', {}, 'router', 'т' * 2000, FAST, 'simple', ['classify', 'answer']),
        ('SIMPLE', {}, None, 'Вопрос', FAST, 'simple', ['classify', 'answer']),
        ('COMPLEX', {}, 'router', 'Вопрос', STRONG, 'complex', ['classify', 'answer']),
        ('Не знаю', {}, 'router', 'Вопрос', STRONG, 'classifier_error', ['classify', 'answer']),
        (
            httpx.Response(500, json={}),
            {},
            'router',
            'Вопрос',
            STRONG,
            'classifier_error',
            ['classify', 'answer'],
        ),
        (
            httpx.ReadTimeout('timed out'),
            {},
            'router',
            'Вопрос',
            STRONG,
            'classifier_error',
            ['classify', 'answer'],
        ),
    ],
)
async def test_model_choice(verdict, overrides, group, content, model, reason, purposes):
    chad = FakeChad(verdict)

    reply = await routed_service(chad, **overrides).generate_reply(question(content), group=group)

    assert (reply.model, reply.route_reason, reply.is_fallback) == (model, reason, False)
    assert [purpose for purpose, _ in chad.calls] == purposes


# Fallback

MODEL_NOT_FOUND = httpx.Response(404, json={'error': {'type': 'model_not_found'}})


@pytest.mark.parametrize(
    'failure', [httpx.Response(503, json={}), httpx.ReadTimeout('slow'), MODEL_NOT_FOUND, '']
)
@pytest.mark.parametrize(
    ('verdict', 'failed', 'answered'), [('COMPLEX', 'strong', FAST), ('SIMPLE', 'fast', STRONG)]
)
async def test_other_model_answers_when_chosen_one_fails(verdict, failed, answered, failure):
    chad = FakeChad(verdict, **{failed: failure})

    reply = await routed_service(chad).generate_reply(question(), group='router')

    assert (reply.model, reply.is_fallback) == (answered, True)
    assert reply.route_reason == verdict.lower()


@pytest.mark.parametrize(
    ('status', 'error', 'code'),
    [
        (401, {}, 'chad_auth_error'),
        (429, {}, 'chad_quota_exceeded'),
        (400, {'code': 'context_length_exceeded'}, 'context_too_long'),
    ],
)
async def test_errors_that_other_model_cannot_fix_are_not_retried(status, error, code):
    chad = FakeChad('COMPLEX', strong=httpx.Response(status, json={'error': error}))

    with pytest.raises(ChatServiceError) as raised:
        await routed_service(chad).generate_reply(question(), group='router')

    assert raised.value.code == code
    assert [purpose for purpose, _ in chad.calls] == ['classify', 'answer']


async def test_control_group_has_no_fallback():
    chad = FakeChad(strong=httpx.Response(503, json={}))

    with pytest.raises(ChatServiceError):
        await routed_service(chad).generate_reply(question(), group='control')

    assert chad.calls == [('answer', STRONG)]


async def test_error_of_second_attempt_is_reported_when_both_fail():
    chad = FakeChad('SIMPLE', fast=httpx.Response(503, json={}), strong=httpx.ReadTimeout('slow'))

    with pytest.raises(ChatServiceError) as raised:
        await routed_service(chad).generate_reply(question(), group='router')

    assert raised.value.code == 'chad_timeout'
    assert [purpose for purpose, _ in chad.calls] == ['classify', 'answer', 'answer']


# Settings


@pytest.mark.parametrize('value', ['-1', '101', '5.5', 'половина'])
def test_invalid_control_percent_is_a_configuration_error(guest_client, monkeypatch, value):
    monkeypatch.setenv('CHAD_CONTROL_PERCENT', value)

    response = guest_client.post('/api/chat', json={'messages': question()})

    assert response.status_code == 500
    assert response.json()['code'] == 'configuration_error'
    assert 'CHAD_CONTROL_PERCENT' in response.json()['detail']


def test_control_percent_defaults_to_half(monkeypatch):
    monkeypatch.delenv('CHAD_CONTROL_PERCENT', raising=False)
    assert load_settings().chad_control_percent == 50


# Saved chats


@pytest.mark.parametrize('percent', [0, 100])
def test_group_is_the_same_for_turn_and_all_its_calls(client, percent):
    api, suffix = client
    chat_id = open_chat(api, suffix)
    add_turns(chat_id, count=7, tokens=2000)
    use_service(routed_service(FakeChad('SIMPLE'), chad_control_percent=percent))

    response = api.post(
        f'/api/chats/{chat_id}/messages', json={'id': str(uuid4()), 'content': 'Вопрос'}
    )

    assert response.status_code == 200, response.text
    expected = 'control' if percent == 100 else 'router'
    [turn] = run_sql(
        select(ChatTurn.experiment_group, ChatTurn.route_reason).where(
            ChatTurn.chat_id == UUID(chat_id), ChatTurn.position == 8
        )
    )
    assert tuple(turn) == (expected, 'control' if percent == 100 else 'simple')
    calls = run_sql(
        select(ModelCall.purpose, ModelCall.experiment_group, ModelCall.attempt_id).where(
            ModelCall.chat_id == UUID(chat_id)
        )
    )
    purposes = {'summary', 'answer'} if percent == 100 else {'summary', 'classify', 'answer'}
    assert {call.purpose for call in calls} == purposes
    assert {call.experiment_group for call in calls} == {expected}
    assert len({call.attempt_id for call in calls}) == 1


def test_no_group_while_routing_is_disabled():
    assert chad_service(FakeChad()).group_for(uuid4()) is None
    assert routed_service(FakeChad(), chat_mode='demo').group_for(uuid4()) is None
