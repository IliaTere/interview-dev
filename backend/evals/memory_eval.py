"""Does the chat still know a fact from its first message after a long conversation?

The same question is asked with the old memory (last 10 messages) and the new one.
The filler dialogue is synthetic, so this shows that facts survive, not overall quality.

Run from backend/: uv run --locked python -m evals.memory_eval
"""

import asyncio
from dataclasses import dataclass

from evals.common import Api
from services.memory import Message, Turn, build_context, turn_tokens, turns_to_compress
from services.summary import clean_summary, summary_messages

OLD_WINDOW_MESSAGES = 10
FILLER_PASSES = 3
TOPICS = (
    'выбор велосипеда для города',
    'уход за комнатными растениями',
    'история чая',
    'подготовка доклада',
    'устройство кофемолки',
    'правила настольного тенниса',
    'ремонт деревянного стула',
    'наблюдение за птицами',
    'хранение зимней одежды',
    'фотография на закате',
    'выпечка хлеба',
    'организация книжной полки',
)


@dataclass(frozen=True)
class Scenario:
    fact: str
    question: str
    expected: str


SCENARIOS = (
    Scenario(
        'У меня аллергия на арахис, учитывай это в советах про еду.',
        'На какой продукт у меня аллергия?',
        'арахис',
    ),
    Scenario(
        'Бюджет проекта — 340 тысяч рублей, больше не дадут.',
        'Какой у проекта бюджет? Назови число.',
        '340',
    ),
    Scenario(
        'Мой проект называется «Северный мост», запуск 17 марта.',
        'На какое число назначен запуск проекта?',
        '17',
    ),
    Scenario(
        'Мы решили писать сервис на Elixir, это не обсуждается.',
        'На каком языке мы решили писать сервис?',
        'elixir',
    ),
    Scenario(
        'Мою собаку зовут Бублик, она боится грозы.',
        'Как зовут мою собаку?',
        'бублик',
    ),
)


def filler(topic: str) -> tuple[str, str]:
    question = f'Расскажи подробнее про тему «{topic}»: с чего начать и каких ошибок избегать?'
    steps = (
        f'Шаг {number}. В теме «{topic}» сначала определите цель и условия, затем сравните '
        'два-три варианта, проверьте выбранный на небольшом примере и запишите, что сработало.'
        for number in range(1, 10)
    )
    return question, '\n'.join(steps)


def dialogue(scenario: Scenario) -> list[Turn]:
    fillers = [filler(topic) for topic in TOPICS * FILLER_PASSES]
    pairs = [(scenario.fact, 'Понял, буду учитывать.'), *fillers]
    return [Turn(position, *pair) for position, pair in enumerate(pairs, start=1)]


def old_context(turns: list[Turn], question: str) -> list[Message]:
    history = []
    for turn in turns:
        history.append({'role': 'user', 'content': turn.user})
        history.append({'role': 'assistant', 'content': turn.assistant})
    return [*history, {'role': 'user', 'content': question}][-OLD_WINDOW_MESSAGES:]


async def new_context(api: Api, turns: list[Turn], question: str) -> tuple[list[Message], int]:
    """Replay the dialogue turn by turn, compressing exactly when the application would."""
    summary, tail, compressions = None, [], 0
    for turn in turns:
        tail = [*tail, turn]
        batch = turns_to_compress(tail)
        if not batch:
            continue
        text = await api.ask(api.settings.chad_fast_model, summary_messages(summary, batch))
        updated = clean_summary(text)
        if updated is not None:
            summary, tail, compressions = updated, tail[len(batch) :], compressions + 1
    return build_context(summary, tail, question), compressions


async def run(api: Api, scenario: Scenario) -> tuple[bool, bool]:
    turns = dialogue(scenario)
    context, compressions = await new_context(api, turns, scenario.question)
    old, new = await asyncio.gather(
        api.ask(api.settings.chad_model, old_context(turns, scenario.question)),
        api.ask(api.settings.chad_model, context),
    )
    size = sum(turn_tokens(turn) for turn in turns)
    print(f'\n{scenario.question} (история ~{size} токенов, сжатий: {compressions})')
    print(f'  старая память: {old[:150]!r}\n  новая память:  {new[:150]!r}')
    return scenario.expected in old.lower(), scenario.expected in new.lower()


async def main() -> None:
    api = Api()
    results = await asyncio.gather(*(run(api, scenario) for scenario in SCENARIOS))
    old, new = (sum(column) for column in zip(*results, strict=True))
    print(f'\nСтарое {old}/{len(results)}, новое {new}/{len(results)}')
    api.print_cost()


if __name__ == '__main__':
    asyncio.run(main())
