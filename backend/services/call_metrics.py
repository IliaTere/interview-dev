import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from models import ModelCall

logger = logging.getLogger(__name__)

CallPurpose = str


@dataclass(frozen=True)
class CallRecord:
    purpose: CallPurpose
    model: str
    status: str
    latency_ms: int
    prompt_tokens: int | None = None
    cached_tokens: int | None = None
    completion_tokens: int | None = None
    cost_rub: Decimal | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


OnCall = Callable[[CallRecord], None]


def ignore_call(_: CallRecord) -> None:
    pass


@dataclass(frozen=True)
class Price:
    prompt: Decimal
    cached: Decimal
    completion: Decimal


PRICES = {
    'gpt-4.1-mini': Price(Decimal('54.40'), Decimal('13.60'), Decimal('217.60')),
    'gpt-6.2-sol': Price(Decimal('272.00'), Decimal('13.60'), Decimal('1360.00')),
}


def calculate_cost(
    model: str, prompt_tokens: int | None, cached_tokens: int | None, completion_tokens: int | None
) -> Decimal | None:
    if prompt_tokens is None or completion_tokens is None or model not in PRICES:
        return None
    price = PRICES[model]
    cached = cached_tokens or 0
    regular = max(0, prompt_tokens - cached)
    return (
        regular * price.prompt + cached * price.cached + completion_tokens * price.completion
    ) / Decimal(1_000_000)


class ModelCallRecorder:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def save(
        self,
        chat_id: UUID,
        turn_id: UUID,
        attempt_id: UUID,
        experiment_group: str | None,
        records: list[CallRecord],
    ) -> None:
        if not records:
            return
        try:
            async with self._factory() as session, session.begin():
                session.add_all(
                    ModelCall(
                        chat_id=chat_id,
                        turn_id=turn_id,
                        attempt_id=attempt_id,
                        experiment_group=experiment_group,
                        purpose=record.purpose,
                        model=record.model,
                        status=record.status,
                        prompt_tokens=record.prompt_tokens,
                        cached_tokens=record.cached_tokens,
                        completion_tokens=record.completion_tokens,
                        cost_rub=record.cost_rub,
                        latency_ms=record.latency_ms,
                        created_at=record.created_at,
                    )
                    for record in records
                )
        except Exception as exc:
            logger.error('Failed to record model calls: %s', type(exc).__name__)
