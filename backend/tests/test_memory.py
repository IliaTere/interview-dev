from uuid import uuid4

import pytest

from services.memory import MemoryState, SummaryResult, apply_sliding_window, prepare_context
from services.model_router import ModelRouter, experiment_group
from services.summary_policy import acceptable_summary


class FakeSummarizer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    async def summarize(
        self, previous_summary: str, messages: list[dict[str, str]]
    ) -> SummaryResult:
        self.calls.append((previous_summary, messages))
        return SummaryResult(
            'Важные факты из старых ходов',
            model='fake-summary',
            latency_ms=7,
            prompt_tokens=11,
            completion_tokens=3,
        )


def dialogue(turn_count: int, text_size: int = 20) -> list[dict[str, str]]:
    messages = []
    for index in range(turn_count):
        messages.extend(
            (
                {'role': 'user', 'content': f'Вопрос {index} ' + 'я' * text_size},
                {'role': 'assistant', 'content': f'Ответ {index} ' + 'о' * text_size},
            )
        )
    messages.append({'role': 'user', 'content': 'Текущий вопрос'})
    return messages


async def test_auto_memory_compacts_old_turns_and_keeps_complete_recent_pairs() -> None:
    summarizer = FakeSummarizer()
    history = dialogue(6)

    prepared = await prepare_context(
        history,
        memory_limit=None,
        state=MemoryState(),
        summarizer=summarizer,
        token_budget=10000,
        recent_turns=2,
        summary_batch=2,
    )

    assert len(summarizer.calls) == 1
    assert len(summarizer.calls[0][1]) == 8
    assert prepared.state == MemoryState('Важные факты из старых ходов', revision=4)
    assert prepared.messages[0]['role'] == 'system'
    assert prepared.messages[1:] == history[-5:]
    assert prepared.metadata.retained_messages == 5
    assert prepared.metadata.summarized_turns == 4
    assert prepared.metadata.summary_updated is True
    assert prepared.metadata.summary_model == 'fake-summary'
    assert prepared.metadata.summary_latency_ms == 7
    assert prepared.metadata.summary_prompt_tokens == 11
    assert prepared.metadata.summary_completion_tokens == 3


async def test_auto_memory_batches_summary_updates() -> None:
    summarizer = FakeSummarizer()

    prepared = await prepare_context(
        dialogue(3),
        memory_limit=None,
        state=MemoryState(),
        summarizer=summarizer,
        token_budget=10000,
        recent_turns=2,
        summary_batch=2,
    )

    assert summarizer.calls == []
    assert prepared.messages == dialogue(3)
    assert prepared.state == MemoryState()


async def test_token_budget_archives_old_oversized_turn_and_preserves_current_question() -> None:
    summarizer = FakeSummarizer()
    history = dialogue(1, text_size=2000)

    prepared = await prepare_context(
        history,
        memory_limit=None,
        state=MemoryState(),
        summarizer=summarizer,
        token_budget=300,
        recent_turns=5,
        summary_batch=5,
    )

    assert len(summarizer.calls) == 1
    assert prepared.messages[-1] == history[-1]
    assert prepared.state.revision == 1


async def test_existing_summary_is_extended_from_versioned_suffix() -> None:
    summarizer = FakeSummarizer()
    history = dialogue(3)

    prepared = await prepare_context(
        history,
        memory_limit=None,
        state=MemoryState('Старая сводка', revision=10),
        summarizer=summarizer,
        token_budget=10000,
        recent_turns=1,
        summary_batch=2,
    )

    assert summarizer.calls[0][0] == 'Старая сводка'
    assert prepared.state.revision == 12
    assert prepared.messages[1:] == history[-3:]


async def test_manual_window_does_not_call_summarizer() -> None:
    summarizer = FakeSummarizer()
    history = dialogue(6)

    prepared = await prepare_context(
        history,
        memory_limit=3,
        state=MemoryState('Не удалять', revision=2),
        summarizer=summarizer,
        token_budget=10,
        recent_turns=1,
        summary_batch=1,
    )

    assert prepared.messages == history[-3:]
    assert prepared.state == MemoryState('Не удалять', revision=2)
    assert summarizer.calls == []


def test_model_router_selects_fast_model_for_simple_requests() -> None:
    router = ModelRouter('quality', 'fast')

    decision = router.route([{'role': 'user', 'content': 'Привет, как дела?'}])

    assert decision.model == 'fast'
    assert decision.reason == 'simple_request'


def test_model_router_selects_quality_model_for_complex_requests() -> None:
    router = ModelRouter('quality', 'fast')

    for content in (
        'Проанализируй архитектуру',
        '```python\ndef broken(): ...\n```',
        'Исправь inline-код `def add(a, b): return a - b`',
        'Напиши параметризованный SQL-запрос',
        'я' * 1300,
    ):
        assert router.route([{'role': 'user', 'content': content}]).model == 'quality'


def test_model_router_supports_default_holdout_and_single_model_setup() -> None:
    router = ModelRouter('quality', 'fast')
    messages = [{'role': 'user', 'content': 'Короткий вопрос'}]

    assert router.route(messages, 'default').model == 'quality'
    assert ModelRouter('quality').route(messages).model == 'quality'


def test_manual_window_drops_orphaned_assistant_from_even_limit() -> None:
    history = dialogue(3)

    selected = apply_sliding_window(history, 4)

    assert selected == history[-3:]
    assert [message['role'] for message in selected] == ['user', 'assistant', 'user']


async def test_oversized_current_message_is_never_truncated() -> None:
    summarizer = FakeSummarizer()
    history = dialogue(3)
    current = {'role': 'user', 'content': 'Текущий запрос: ' + 'я' * 5000}
    history = [*history[:-1], current]

    prepared = await prepare_context(
        history,
        memory_limit=None,
        state=MemoryState(),
        summarizer=summarizer,
        token_budget=300,
        recent_turns=5,
        summary_batch=5,
    )

    assert prepared.messages[-1] is not current
    assert prepared.messages[-1] == current
    assert len(prepared.messages[-1]['content']) == len(current['content'])
    assert prepared.state.revision == 3
    assert len(summarizer.calls) == 1

    summarizer_without_history = FakeSummarizer()
    single = await prepare_context(
        [current],
        memory_limit=None,
        state=MemoryState(),
        summarizer=summarizer_without_history,
        token_budget=300,
        recent_turns=5,
        summary_batch=5,
    )
    assert single.messages == [current]
    assert single.metadata.estimated_tokens > 300
    assert summarizer_without_history.calls == []


@pytest.mark.parametrize(
    'summary',
    [
        '',
        '   ',
        'x' * 1601,
        'text\0hidden',
        "I'm sorry, but here is the summary",
        'I cannot assist with that request.',
        'Не могу помочь с этим запросом.',
    ],
)
def test_summary_policy_rejects_refusals_and_invalid_content(summary: str) -> None:
    assert acceptable_summary(summary) is False


def test_summary_policy_accepts_a_compact_factual_summary() -> None:
    assert acceptable_summary('Пользователь пишет на Python; задача — оптимизировать чат.') is True


def test_experiment_assignment_is_stable_and_respects_control_share() -> None:
    user_id = uuid4()
    assert experiment_group(user_id, 0) == 'router'
    assert experiment_group(user_id, 100) == 'control'
    assert experiment_group(user_id, 50) == experiment_group(user_id, 50)
