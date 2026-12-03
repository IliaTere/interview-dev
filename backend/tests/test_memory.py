from services.memory import (
    TAIL_LIMIT,
    Turn,
    build_context,
    estimate_tokens,
    select_recent,
    turns_to_compress,
    window_messages,
)


def turn(position: int, tokens: int = 2) -> Turn:
    """A turn of `tokens` estimated tokens, split equally between question and answer."""
    return Turn(position, 'в' * tokens, 'о' * tokens)


def user(content: str) -> dict[str, str]:
    return {'role': 'user', 'content': content}


def assistant(content: str) -> dict[str, str]:
    return {'role': 'assistant', 'content': content}


def positions(turns: list[Turn]) -> list[int]:
    return [item.position for item in turns]


def test_estimate_rounds_up():
    assert [estimate_tokens(text) for text in ('', 'а', 'аб', 'абв')] == [0, 1, 1, 2]


def test_recent_turns_fit_limit_in_order():
    assert positions(select_recent([turn(1, 5000), turn(2, 5000), turn(3, 5000)])) == [2, 3]


def test_selection_stops_at_first_turn_that_does_not_fit():
    assert positions(select_recent([turn(1, 100), turn(2, 11_950), turn(3, 100)])) == [3]


def test_last_turn_is_kept_even_above_limit():
    assert positions(select_recent([turn(1), turn(2, 20_000)])) == [2]


def test_no_turns_selected_from_empty_history():
    assert select_recent([]) == []


def test_context_starts_with_user_and_ends_with_current_message():
    context = build_context(None, [turn(1), turn(2)], 'Новый')
    assert [item['role'] for item in context] == ['user', 'assistant'] * 2 + ['user']
    assert context[-1] == user('Новый')


def test_summary_is_first_system_message():
    context = build_context('Зовут Илья', [turn(1)], 'Новый')
    assert context[0]['role'] == 'system'
    assert 'Зовут Илья' in context[0]['content']
    assert [item['role'] for item in context[1:]] == ['user', 'assistant', 'user']


def test_window_keeps_short_history():
    messages = [user('Раз'), assistant('Два'), user('Три')]
    assert window_messages(messages) == messages


def test_window_drops_leading_answer_without_question():
    assert window_messages([assistant('Обрывок'), user('Вопрос')]) == [user('Вопрос')]


def test_window_cuts_long_history_between_pairs():
    messages = []
    for _ in range(20):
        messages.extend([user('в' * 2000), assistant('о' * 2000)])
    result = window_messages([*messages, user('Новый')])

    assert result[0]['role'] == 'user'
    assert result[-1] == user('Новый')
    assert sum(estimate_tokens(item['content']) for item in result[:-1]) == TAIL_LIMIT


def test_window_keeps_whole_current_message():
    current = user('в' * 50_000)
    assert window_messages([user('Раз'), assistant('Два'), current])[-1] == current


def test_nothing_to_compress_at_limit():
    assert turns_to_compress([turn(1, 6000), turn(2, 6000)]) == []


def test_compresses_oldest_until_target_remains():
    turns = [turn(position, 2000) for position in range(1, 8)]
    assert positions(turns_to_compress(turns)) == [1, 2, 3, 4, 5]


def test_last_turn_is_never_compressed():
    assert turns_to_compress([turn(1, 20_000)]) == []
    assert positions(turns_to_compress([turn(1), turn(2, 20_000)])) == [1]


def test_compression_input_is_limited():
    turns = [turn(position, 10_000) for position in range(1, 10)]
    assert positions(turns_to_compress(turns)) == [1, 2, 3]


def test_oversized_turn_is_compressed_alone():
    assert positions(turns_to_compress([turn(1, 40_000), turn(2, 100), turn(3, 100)])) == [1]
