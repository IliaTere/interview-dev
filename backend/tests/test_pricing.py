from decimal import Decimal

import pytest

from integrations.chad import Usage
from services.pricing import cost_rub


@pytest.mark.parametrize(
    ('model', 'usage', 'expected'),
    [
        ('gpt-6.2-sol', Usage(1500, 0, 500), Decimal('1.088')),
        ('gpt-6.2-sol', Usage(1500, 1000, 500), Decimal('0.8296')),
        ('claude-5.5-haiku', Usage(1500, 0, 500), Decimal('0.0544')),
        ('unknown-model', Usage(1500, 0, 500), None),
        ('gpt-6.2-sol', None, None),
    ],
)
def test_cost_rub(model, usage, expected):
    assert cost_rub(model, usage) == expected
