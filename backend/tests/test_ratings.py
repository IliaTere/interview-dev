from uuid import uuid4

import pytest
from helpers import make_account, open_chat


@pytest.fixture
def answered(client):
    """API client, test suffix, chat URL and the ID of its only turn."""
    api, suffix = client
    url = f'/api/chats/{open_chat(api, suffix)}'
    turn_id = str(uuid4())
    assert api.post(f'{url}/messages', json={'id': turn_id, 'content': 'Вопрос'}).status_code == 200
    return api, suffix, url, turn_id


def shown_ratings(api, url: str) -> list[int | None]:
    return [message['rating'] for message in api.get(url).json()['messages']]


def test_rating_can_be_set_changed_and_removed(answered):
    api, _, url, turn_id = answered
    before = api.get(url).json()
    assert shown_ratings(api, url) == [None, None]
    assert {message['turn_id'] for message in before['messages']} == {turn_id}

    for rating in (1, -1, None):
        response = api.put(f'{url}/turns/{turn_id}/rating', json={'rating': rating})
        assert response.status_code == 204
        assert shown_ratings(api, url) == [None, rating]

    assert api.get(url).json()['chat'] == before['chat']


@pytest.mark.parametrize('body', [{}, {'rating': 0}, {'rating': 2}, {'rating': 'good'}])
def test_invalid_rating_is_rejected(answered, body):
    api, _, url, turn_id = answered
    assert api.put(f'{url}/turns/{turn_id}/rating', json=body).status_code == 422


def test_only_owner_can_rate_existing_turn(answered):
    api, suffix, url, turn_id = answered
    unknown = api.put(f'{url}/turns/{uuid4()}/rating', json={'rating': 1})
    assert (unknown.status_code, unknown.json()['code']) == (404, 'turn_not_found')

    api.cookies.clear()
    assert make_account(api, f'second-{suffix}').status_code == 201
    foreign = api.put(f'{url}/turns/{turn_id}/rating', json={'rating': 1})
    assert (foreign.status_code, foreign.json()['code']) == (404, 'chat_not_found')
