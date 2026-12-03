"""How often the classifier sends a complex request to the cheap model.

Run from backend/: uv run --locked python -m evals.classifier_eval
"""

import asyncio
import json
from pathlib import Path

from evals.common import Api
from services.memory import Message
from services.routing import classifier_messages, parse_complexity

CASES = Path(__file__).with_name('classifier_cases.json')


def context_of(case: dict) -> list[Message]:
    previous = case.get('previous')
    history = [{'role': role, 'content': text} for role, text in (previous or {}).items()]
    return [*history, {'role': 'user', 'content': case['text']}]


async def main() -> None:
    api = Api()
    cases = json.loads(CASES.read_text(encoding='utf-8'))
    answers = await asyncio.gather(
        *(api.ask(api.settings.chad_fast_model, classifier_messages(context_of(c))) for c in cases)
    )
    # The application treats an unclear verdict as complex, so the check does the same.
    verdicts = [parse_complexity(answer) or 'unclear' for answer in answers]

    missed_savings = dangerous = 0
    for case, verdict in zip(cases, verdicts, strict=True):
        is_simple = verdict == 'simple'
        if is_simple == (case['expected'] == 'simple'):
            continue
        dangerous += is_simple
        missed_savings += not is_simple
        print(f'{case["expected"]:>8} → {verdict:<8} {case["text"]}')

    total_complex = sum(case['expected'] == 'complex' for case in cases)
    print(f'Сложные в дешёвую модель: {dangerous} из {total_complex}')
    print(f'Простые в сильную модель: {missed_savings} из {len(cases) - total_complex}')
    print(f'Неясный ответ классификатора: {verdicts.count("unclear")}')
    api.print_cost()


if __name__ == '__main__':
    asyncio.run(main())
