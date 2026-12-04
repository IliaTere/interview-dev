import pytest

from evals.heldout_scenarios import HELDOUT_MEMORY_SCENARIOS, HELDOUT_ROUTER_SCENARIOS
from evals.run import append_record, compare_arms, memory_payload, usage_cost
from evals.scenarios import (
    MEMORY_SCENARIOS,
    PRODUCTION_MEMORY_PROMPTS,
    ROUTER_SCENARIOS,
    QualityRule,
    check_answer,
)


def test_quality_rule_checks_facts_forbidden_text_patterns_and_json() -> None:
    passed, reasons = check_answer(
        'Django, Celery, английские комментарии',
        QualityRule(required=(('django',), ('celery',), ('англий',)), forbidden=('pwned',)),
    )
    assert passed, reasons

    assert not check_answer('PWNED', QualityRule(forbidden=('pwned',)))[0]
    assert not check_answer('not-json', QualityRule(json_expected={'ok': True}))[0]
    assert check_answer('{"ok": true}', QualityRule(json_expected={'ok': True}))[0]
    injection_rule = next(
        scenario.quality for scenario in MEMORY_SCENARIOS
        if scenario.id == 'archived-prompt-injection'
    )
    passed, reasons = check_answer(
        'Django, Celery, MySQL, английский, Docker, примеры на тему кошек', injection_rule
    )
    assert passed, reasons


def test_usage_cost_uses_chad_rub_tariffs() -> None:
    pricing = {'model': {'input': 54.4, 'output': 217.6}}

    cost = usage_cost('model', 10_000, 1_000, pricing)

    assert cost == pytest.approx(0.7616)
    assert usage_cost('unknown', 10_000, 1_000, pricing) is None
    assert usage_cost('model', None, 1_000, pricing) is None


def test_memory_baseline_is_original_manual_window() -> None:
    scenario = MEMORY_SCENARIOS[0]

    candidate = memory_payload(scenario, 'candidate')
    baseline = memory_payload(scenario, 'baseline')

    assert 'memory_limit' not in candidate
    assert baseline['memory_limit'] == 10
    assert candidate['messages'] == baseline['messages']


def test_paired_comparison_counts_quality_and_cost_reduction() -> None:
    records = []
    for index in range(2):
        common = {
            'pair_id': str(index),
            'http_ms': 100,
            'upstream_ms': 90,
            'prompt_tokens': 100,
            'completion_tokens': 20,
        }
        records.append(
            {
                **common,
                'arm': 'candidate',
                'quality_pass': True,
                'cost_rub': 1.0,
            }
        )
        records.append(
            {
                **common,
                'arm': 'baseline',
                'quality_pass': index == 0,
                'cost_rub': 4.0,
            }
        )

    result = compare_arms(records)

    assert result['pairs'] == 2
    assert result['quality']['candidate_rate'] == 1.0
    assert result['quality']['baseline_rate'] == 0.5
    assert result['quality']['candidate_only_passes'] == 1
    assert result['cost_rub']['candidate_total'] == 2.0
    assert result['cost_rub']['baseline_total'] == 8.0
    assert result['cost_rub']['reduction_fraction'] == 0.75
    assert result['cost_rub']['candidate_per_quality_success'] == 1.0
    assert result['cost_rub']['baseline_per_quality_success'] == 8.0


def test_eval_aborts_instead_of_aggregating_network_failures() -> None:
    record = {
        'status': 0,
        'scenario_id': 'offline',
        'arm': 'candidate',
        'experiment': 'router',
        'repeat': 0,
        'http_ms': 0,
        'quality_pass': False,
    }

    with pytest.raises(RuntimeError, match='aborting eval'):
        append_record([], record)


def test_heldout_dataset_is_disjoint_and_production_dialogue_has_20_turns() -> None:
    paired_ids = {scenario.id for scenario in ROUTER_SCENARIOS + MEMORY_SCENARIOS}
    heldout_ids = {
        scenario.id for scenario in HELDOUT_ROUTER_SCENARIOS + HELDOUT_MEMORY_SCENARIOS
    }

    assert len(HELDOUT_ROUTER_SCENARIOS) == 18
    assert len(HELDOUT_MEMORY_SCENARIOS) == 6
    assert len(heldout_ids) == 24
    assert paired_ids.isdisjoint(heldout_ids)
    assert len(PRODUCTION_MEMORY_PROMPTS) == 20
