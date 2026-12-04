from dataclasses import dataclass
from decimal import Decimal

from integrations.chad import Usage

TOKENS_PER_PRICE_UNIT = 1_000_000


@dataclass(frozen=True)
class Price:
    """Rubles per million tokens."""

    prompt: Decimal
    cached: Decimal
    completion: Decimal


# GET https://ask.chadgpt.ru/api/v1/models on 2026-12-03. Tokens are stored with every call,
# so the history can be recalculated when prices change.
PRICES = {
    'gpt-6.2-sol': Price(Decimal('272.00'), Decimal('13.60'), Decimal('1360.00')),
    'claude-5.5-haiku': Price(Decimal('13.60'), Decimal('1.36'), Decimal('68.00')),
    'gpt-6-luna': Price(Decimal('13.60'), Decimal('1.36'), Decimal('68.00')),
}


def cost_rub(model: str, usage: Usage | None) -> Decimal | None:
    """Cost of one call; None means "unknown", which must not be counted as free."""
    price = PRICES.get(model)
    if price is None or usage is None:
        return None
    total = (
        (usage.prompt_tokens - usage.cached_tokens) * price.prompt
        + usage.cached_tokens * price.cached
        + usage.completion_tokens * price.completion
    )
    return total / TOKENS_PER_PRICE_UNIT
