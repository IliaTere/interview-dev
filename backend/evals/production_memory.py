import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from config import load_env_files
from evals.run import append_record, execute_call, fetch_pricing
from evals.scenarios import (
    PRODUCTION_MEMORY_PROMPTS,
    PRODUCTION_MEMORY_QUALITY,
    QualityRule,
)


def run_arm(
    client: httpx.Client,
    pricing: dict[str, dict[str, float]],
    arm: str,
    repeat: int,
    turn_limit: int,
) -> dict[str, Any]:
    history: list[dict[str, str]] = []
    memory: dict[str, Any] | None = None
    records = []
    prompts = PRODUCTION_MEMORY_PROMPTS[:turn_limit]
    for index, prompt in enumerate(prompts):
        turn = index + 1
        is_final = turn == len(PRODUCTION_MEMORY_PROMPTS)
        payload: dict[str, Any] = {
            'messages': [*history, {'role': 'user', 'content': prompt}],
            'model_mode': 'auto',
        }
        if arm == 'baseline':
            payload['memory_limit'] = 10
        elif memory is not None:
            payload['memory'] = memory
        result = execute_call(
            client,
            payload,
            PRODUCTION_MEMORY_QUALITY if is_final else QualityRule(),
            pricing,
        )
        record = {
            **result,
            'experiment': 'production_memory',
            'scenario_id': 'production-20-turn',
            'category': 'production_thresholds',
            'pair_id': f'production-20-turn:{repeat}',
            'repeat': repeat,
            'arm': arm,
            'turn': turn,
            'requested_mode': 'auto_memory' if arm == 'candidate' else 'manual_10',
        }
        append_record(records, record)
        if record['status'] != 200:
            raise RuntimeError(f'HTTP error at turn {turn}; aborting production memory eval')
        if arm == 'candidate':
            memory = result['memory_state']
        history.extend((
            {'role': 'user', 'content': prompt},
            {'role': 'assistant', 'content': result['reply']},
        ))

    if any(record.get('cost_rub') is None for record in records):
        raise RuntimeError('Missing usage prevents full conversation cost accounting')
    final = records[-1]
    return {
        'repeat': repeat,
        'arm': arm,
        'quality_pass': final['quality_pass'],
        'quality_reasons': final['quality_reasons'],
        'final_reply': final['reply'],
        'final_summary_revision': final['summary_revision'],
        'summary_update_turns': [record['turn'] for record in records if record['summary_updated']],
        'total_cost_rub': sum(record['cost_rub'] for record in records),
        'total_http_ms': sum(record['http_ms'] for record in records),
        'total_upstream_ms': sum(record['upstream_ms'] for record in records),
        'total_prompt_tokens': sum(record['prompt_tokens'] for record in records),
        'total_completion_tokens': sum(record['completion_tokens'] for record in records),
        'records': records,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8002')
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--turns', type=int, default=20)
    parser.add_argument('--output', default='evals/results/production-memory.json')
    args = parser.parse_args()
    if args.repeats < 1 or not 1 <= args.turns <= len(PRODUCTION_MEMORY_PROMPTS):
        parser.error('Invalid repeats or turns')
    return args


def main() -> None:
    load_env_files()
    args = parse_args()
    pricing = fetch_pricing()
    conversations = []
    with httpx.Client(base_url=args.base_url, timeout=90) as client:
        health = client.get('/api/health')
        health.raise_for_status()
        if health.json().get('mode') != 'chad':
            raise RuntimeError('Production memory eval requires CHAT_MODE=chad')
        for repeat in range(args.repeats):
            arms = ['candidate', 'baseline']
            if repeat % 2:
                arms.reverse()
            for arm in arms:
                conversations.append(run_arm(client, pricing, arm, repeat, args.turns))

    comparisons = []
    for repeat in range(args.repeats):
        candidate = next(
            item
            for item in conversations
            if item['repeat'] == repeat and item['arm'] == 'candidate'
        )
        baseline = next(
            item for item in conversations if item['repeat'] == repeat and item['arm'] == 'baseline'
        )
        comparisons.append({
            'repeat': repeat,
            'candidate_quality': candidate['quality_pass'],
            'baseline_quality': baseline['quality_pass'],
            'candidate_cost_rub': candidate['total_cost_rub'],
            'baseline_cost_rub': baseline['total_cost_rub'],
            'candidate_http_ms': candidate['total_http_ms'],
            'baseline_http_ms': baseline['total_http_ms'],
        })
    output = {
        'created_at': datetime.now(UTC).isoformat(),
        'base_url': args.base_url,
        'expected_context_settings': {'recent_turns': 12, 'summary_batch': 6, 'token_budget': 6000},
        'turns_per_conversation': args.turns,
        'pricing_rub_per_million_tokens': {
            model: pricing[model]
            for model in ('gpt-4.1-mini', 'gpt-6.2-sol')
            if model in pricing
        },
        'comparisons': comparisons,
        'conversations': conversations,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({
        'comparisons': comparisons,
        'candidate_summary_turns': [
            item['summary_update_turns'] for item in conversations if item['arm'] == 'candidate'
        ],
        'candidate_final_summary_revision': [
            item['final_summary_revision'] for item in conversations if item['arm'] == 'candidate'
        ],
    }, ensure_ascii=False), flush=True)
    print(f'Results: {path}', flush=True)


if __name__ == '__main__':
    main()
