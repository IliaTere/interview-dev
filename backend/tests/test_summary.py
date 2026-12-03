import json

import pytest

from services.memory import Turn
from services.summary import MAX_SUMMARY_CHARS, clean_summary, demo_summary, summary_messages


@pytest.mark.parametrize('text', ['', '  \n', 'а\0б', 'а' * (MAX_SUMMARY_CHARS + 1)])
def test_unusable_summary_is_rejected(text):
    assert clean_summary(text) is None


def test_summary_is_stripped():
    assert clean_summary('  Зовут Илья \n') == 'Зовут Илья'
    assert clean_summary('а' * MAX_SUMMARY_CHARS) == 'а' * MAX_SUMMARY_CHARS


def test_dialogue_is_passed_as_data_apart_from_instructions():
    system, data = summary_messages('Зовут Илья', [Turn(3, 'Мой вопрос', 'Твой ответ')])

    assert system['role'] == 'system'
    assert 'Мой вопрос' not in system['content']
    assert data['role'] == 'user'
    assert json.loads(data['content']) == {
        'previous_summary': 'Зовут Илья',
        'turns': [{'user': 'Мой вопрос', 'assistant': 'Твой ответ'}],
    }


def test_demo_summary_keeps_start_of_every_question_and_previous_text():
    summary = demo_summary('Раньше', [Turn(1, 'Вопрос один', 'Ответ'), Turn(2, 'Второй', 'Ответ')])
    assert all(part in summary for part in ('Раньше', 'Вопрос один', 'Второй'))


def test_demo_summary_never_becomes_unusable():
    turns = [Turn(position, 'в' * 500, 'о') for position in range(200)]
    assert clean_summary(demo_summary('р' * MAX_SUMMARY_CHARS, turns)) is not None
