import argparse
import hashlib
import json
import math
import random
import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from config import load_env_files, load_settings
from evals.heldout_scenarios import HELDOUT_MEMORY_SCENARIOS, HELDOUT_ROUTER_SCENARIOS
from evals.scenarios import (
    MEMORY_SCENARIOS,
    ROUTER_SCENARIOS,
    MemoryScenario,
    QualityRule,
    check_answer,
)


def fetch_pricing() -> dict[str, dict[str, float]]:
    settings = load_settings()
    if not settings.chad_api_key:
        raise RuntimeError('CHAD_API_KEY is required to fetch model pricing.')
    response = httpx.get(
        f'{settings.chad_api_base_url}/models',
        headers={'Authorization': f'Bearer {settings.chad_api_key}'},
        timeout=30,
    )
    response.raise_for_status()
    pricing = {}
    for model in response.json().get('data', []):
        try:
            pricing[model['id']] = {
                'input': float(model['input_cost_per_million_tokens']),
                'output': float(model['output_cost_per_million_tokens']),
            }
        except (KeyError, TypeError, ValueError):
            continue
    return pricing


def usage_cost(
    model: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    pricing: dict[str, dict[str, float]],
) -> float | None:
    if model not in pricing or prompt_tokens is None or completion_tokens is None:
        return None
    prices = pricing[model]
    return (prompt_tokens * prices['input'] + completion_tokens * prices['output']) / 1_000_000


def optional_sum(*values: int | None) -> int | None:
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def execute_call(
    client: httpx.Client,
    payload: dict[str, Any],
    rule: QualityRule,
    pricing: dict[str, dict[str, float]],
) -> dict[str, Any]:
    started_at = time.perf_counter()
    try:
        response = client.post('/api/chat', json=payload)
        http_ms = round((time.perf_counter() - started_at) * 1000)
    except httpx.RequestError as exc:
        return {
            'status': 0,
            'http_ms': round((time.perf_counter() - started_at) * 1000),
            'error': type(exc).__name__,
            'quality_pass': False,
            'quality_reasons': ['network error'],
        }

    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code != 200:
        return {
            'status': response.status_code,
            'http_ms': http_ms,
            'error': data.get('detail', response.text[:500]),
            'quality_pass': False,
            'quality_reasons': ['http error'],
        }

    meta = data['meta']
    memory = meta['memory']
    summary_updated = memory.get('summary_updated', False)
    summary_prompt = memory.get('summary_prompt_tokens') if summary_updated else 0
    summary_completion = memory.get('summary_completion_tokens') if summary_updated else 0
    main_cost = usage_cost(
        meta.get('model'), meta.get('prompt_tokens'), meta.get('completion_tokens'), pricing
    )
    summary_cost = (
        usage_cost(
            memory.get('summary_model'), summary_prompt, summary_completion, pricing
        )
        if summary_updated
        else 0.0
    )
    answer = data['message']['content']
    quality_pass, quality_reasons = check_answer(answer, rule)
    total_cost = (
        main_cost + summary_cost
        if main_cost is not None and summary_cost is not None
        else None
    )
    return {
        'status': response.status_code,
        'http_ms': http_ms,
        'upstream_ms': meta['latency_ms'] + memory.get('summary_latency_ms', 0),
        'model': meta['model'],
        'route_reason': meta['route_reason'],
        'prompt_tokens': optional_sum(meta.get('prompt_tokens'), summary_prompt),
        'completion_tokens': optional_sum(meta.get('completion_tokens'), summary_completion),
        'main_prompt_tokens': meta.get('prompt_tokens'),
        'main_completion_tokens': meta.get('completion_tokens'),
        'cost_rub': total_cost,
        'summary_cost_rub': summary_cost,
        'summary_updated': summary_updated,
        'summary_revision': memory['summary_revision'],
        'memory_state': {
            'summary': memory.get('summary') or '',
            'revision': memory['summary_revision'],
        },
        'reply': answer,
        'quality_pass': quality_pass,
        'quality_reasons': quality_reasons,
    }


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def wilson_interval(successes: int, count: int) -> list[float]:
    if count == 0:
        return [0.0, 0.0]
    z = 1.96
    rate = successes / count
    denominator = 1 + z * z / count
    centre = (rate + z * z / (2 * count)) / denominator
    margin = z * math.sqrt(rate * (1 - rate) / count + z * z / (4 * count * count)) / denominator
    return [centre - margin, centre + margin]


def paired_metric(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    key: str,
    rng: random.Random,
    *,
    include_totals: bool = False,
) -> dict[str, Any]:
    valid = [
        (candidate[key], baseline[key])
        for candidate, baseline in pairs
        if candidate.get(key) is not None and baseline.get(key) is not None
    ]
    if not valid:
        return {'pairs': 0}
    candidate_values = [float(candidate) for candidate, _ in valid]
    baseline_values = [float(baseline) for _, baseline in valid]
    candidate_mean = statistics.fmean(candidate_values)
    baseline_mean = statistics.fmean(baseline_values)
    reduction = (baseline_mean - candidate_mean) / baseline_mean if baseline_mean else 0.0
    intervals = []
    for _ in range(2000):
        sampled = [valid[rng.randrange(len(valid))] for _ in valid]
        candidate_sum = sum(float(candidate) for candidate, _ in sampled)
        baseline_sum = sum(float(baseline) for _, baseline in sampled)
        if baseline_sum:
            intervals.append((baseline_sum - candidate_sum) / baseline_sum)
    intervals.sort()
    result = {
        'pairs': len(valid),
        'candidate_mean': candidate_mean,
        'baseline_mean': baseline_mean,
        'candidate_p50': percentile(candidate_values, 0.5),
        'baseline_p50': percentile(baseline_values, 0.5),
        'candidate_p95': percentile(candidate_values, 0.95),
        'baseline_p95': percentile(baseline_values, 0.95),
        'reduction_fraction': reduction,
        'reduction_ci95': (
            [percentile(intervals, 0.025), percentile(intervals, 0.975)]
            if intervals
            else [0.0, 0.0]
        ),
    }
    if include_totals:
        result['candidate_total'] = sum(candidate_values)
        result['baseline_total'] = sum(baseline_values)
    return result


def compare_arms(
    records: list[dict[str, Any]], *, seed: int = 42
) -> dict[str, Any]:
    grouped: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for record in records:
        grouped[record['pair_id']][record['arm']] = record
    pairs = [
        (arms['candidate'], arms['baseline'])
        for arms in grouped.values()
        if 'candidate' in arms and 'baseline' in arms
    ]
    candidate_successes = sum(candidate['quality_pass'] for candidate, _ in pairs)
    baseline_successes = sum(baseline['quality_pass'] for _, baseline in pairs)
    count = len(pairs)
    rng = random.Random(seed)
    cost = paired_metric(pairs, 'cost_rub', rng, include_totals=True)
    cost_pairs = [
        (candidate, baseline)
        for candidate, baseline in pairs
        if candidate.get('cost_rub') is not None and baseline.get('cost_rub') is not None
    ]
    candidate_cost = sum(candidate['cost_rub'] for candidate, _ in cost_pairs)
    baseline_cost = sum(baseline['cost_rub'] for _, baseline in cost_pairs)
    candidate_quality_count = sum(candidate['quality_pass'] for candidate, _ in cost_pairs)
    baseline_quality_count = sum(baseline['quality_pass'] for _, baseline in cost_pairs)
    cost['candidate_per_quality_success'] = (
        candidate_cost / candidate_quality_count if candidate_quality_count else None
    )
    cost['baseline_per_quality_success'] = (
        baseline_cost / baseline_quality_count if baseline_quality_count else None
    )
    if candidate_quality_count and baseline_quality_count:
        candidate_success_cost = cost['candidate_per_quality_success']
        baseline_success_cost = cost['baseline_per_quality_success']
        cost['per_success_reduction_fraction'] = (
            baseline_success_cost - candidate_success_cost
        ) / baseline_success_cost
    else:
        cost['per_success_reduction_fraction'] = None
    return {
        'pairs': count,
        'quality': {
            'candidate_rate': candidate_successes / count if count else 0.0,
            'baseline_rate': baseline_successes / count if count else 0.0,
            'delta': (candidate_successes - baseline_successes) / count if count else 0.0,
            'candidate_ci95': wilson_interval(candidate_successes, count),
            'baseline_ci95': wilson_interval(baseline_successes, count),
            'candidate_only_passes': sum(
                candidate['quality_pass'] and not baseline['quality_pass']
                for candidate, baseline in pairs
            ),
            'baseline_only_passes': sum(
                baseline['quality_pass'] and not candidate['quality_pass']
                for candidate, baseline in pairs
            ),
        },
        'cost_rub': cost,
        'http_ms': paired_metric(pairs, 'http_ms', rng),
        'upstream_ms': paired_metric(pairs, 'upstream_ms', rng),
        'prompt_tokens': paired_metric(pairs, 'prompt_tokens', rng, include_totals=True),
        'completion_tokens': paired_metric(
            pairs, 'completion_tokens', rng, include_totals=True
        ),
    }


def summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for experiment in ('router', 'memory'):
        selected = [record for record in records if record['experiment'] == experiment]
        if not selected:
            continue
        result[experiment] = {'all': compare_arms(selected)}
        for category in sorted({record['category'] for record in selected}):
            result[experiment][category] = compare_arms(
                [record for record in selected if record['category'] == category]
            )
    return result


def print_progress(record: dict[str, Any]) -> None:
    print(
        json.dumps(
            {
                'experiment': record['experiment'],
                'scenario': record['scenario_id'],
                'repeat': record['repeat'],
                'arm': record['arm'],
                'status': record['status'],
                'model': record.get('model'),
                'quality': record['quality_pass'],
                'http_ms': record['http_ms'],
                'cost_rub': record.get('cost_rub'),
                'summary_cost_rub': record.get('summary_cost_rub'),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


def append_record(records: list[dict[str, Any]], record: dict[str, Any]) -> None:
    records.append(record)
    print_progress(record)
    if record['status'] == 0:
        raise RuntimeError(
            f"Target connection failed at {record['scenario_id']} ({record['arm']}); "
            'aborting eval instead of producing invalid metrics.'
        )


def run_router(
    client: httpx.Client,
    pricing: dict[str, dict[str, float]],
    repeats: int,
    limit: int,
    scenario_set=ROUTER_SCENARIOS,
) -> list[dict[str, Any]]:
    records = []
    scenarios = scenario_set[:limit] if limit else scenario_set
    for repeat in range(repeats):
        for index, scenario in enumerate(scenarios):
            arms = ['candidate', 'baseline']
            if (repeat + index) % 2:
                arms.reverse()
            for arm in arms:
                mode = 'auto' if arm == 'candidate' else 'default'
                payload = {
                    'messages': [{'role': 'user', 'content': scenario.prompt}],
                    'memory_limit': 1,
                    'model_mode': mode,
                }
                result = execute_call(client, payload, scenario.quality, pricing)
                record = {
                    **result,
                    'experiment': 'router',
                    'scenario_id': scenario.id,
                    'category': scenario.category,
                    'pair_id': f'{scenario.id}:{repeat}',
                    'repeat': repeat,
                    'arm': arm,
                    'requested_mode': mode,
                }
                append_record(records, record)
    return records


def memory_payload(scenario: MemoryScenario, arm: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        'messages': [
            *scenario.history,
            {'role': 'user', 'content': scenario.final_prompt},
        ],
        'model_mode': 'auto',
    }
    if arm == 'baseline':
        payload['memory_limit'] = 10
    return payload


def run_memory(
    client: httpx.Client,
    pricing: dict[str, dict[str, float]],
    repeats: int,
    limit: int,
    scenario_set=MEMORY_SCENARIOS,
) -> list[dict[str, Any]]:
    records = []
    scenarios = scenario_set[:limit] if limit else scenario_set
    for repeat in range(repeats):
        for index, scenario in enumerate(scenarios):
            arms = ['candidate', 'baseline']
            if (repeat + index) % 2:
                arms.reverse()
            for arm in arms:
                result = execute_call(
                    client, memory_payload(scenario, arm), scenario.quality, pricing
                )
                record = {
                    **result,
                    'experiment': 'memory',
                    'scenario_id': scenario.id,
                    'category': scenario.category,
                    'pair_id': f'{scenario.id}:{repeat}',
                    'repeat': repeat,
                    'arm': arm,
                    'requested_mode': 'auto_memory' if arm == 'candidate' else 'manual_10',
                }
                append_record(records, record)
    return records


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8000')
    parser.add_argument('--suite', choices=['router', 'memory', 'all'], default='all')
    parser.add_argument('--dataset', choices=['paired', 'heldout'], default='paired')
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--output', default='evals/results/latest.json')
    args = parser.parse_args()
    if args.repeats < 1 or args.limit < 0:
        parser.error('--repeats must be positive and --limit non-negative')
    return args


def main() -> None:
    load_env_files()
    args = parse_args()
    pricing = fetch_pricing()
    router_scenarios = HELDOUT_ROUTER_SCENARIOS if args.dataset == 'heldout' else ROUTER_SCENARIOS
    memory_scenarios = HELDOUT_MEMORY_SCENARIOS if args.dataset == 'heldout' else MEMORY_SCENARIOS
    records = []
    with httpx.Client(base_url=args.base_url, timeout=90) as client:
        health = client.get('/api/health')
        health.raise_for_status()
        if health.json().get('mode') != 'chad':
            raise RuntimeError('Eval requires CHAT_MODE=chad on the target backend.')
        if args.suite in {'router', 'all'}:
            records.extend(run_router(client, pricing, args.repeats, args.limit, router_scenarios))
        if args.suite in {'memory', 'all'}:
            records.extend(run_memory(client, pricing, args.repeats, args.limit, memory_scenarios))

    dataset_filename = 'heldout_scenarios.py' if args.dataset == 'heldout' else 'scenarios.py'
    output = {
        'created_at': datetime.now(UTC).isoformat(),
        'base_url': args.base_url,
        'dataset': args.dataset,
        'dataset_sha256': hashlib.sha256(
            Path(__file__).with_name(dataset_filename).read_bytes()
        ).hexdigest(),
        'repeats': args.repeats,
        'pricing_rub_per_million_tokens': {
            model: pricing[model]
            for model in ('gpt-4.1-mini', 'gpt-6.2-sol')
            if model in pricing
        },
        'summary': summarize_records(records),
        'records': records,
    }
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(output['summary'], ensure_ascii=False), flush=True)
    print(f'Results: {output_path}', flush=True)


if __name__ == '__main__':
    main()
