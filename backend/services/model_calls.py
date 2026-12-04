import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from integrations.chad import Usage
from models import ModelCall

logger = logging.getLogger(__name__)

Purpose = Literal['answer', 'classify', 'summary']


@dataclass(frozen=True)
class CallRecord:
    """Facts about one model call. Never contains message text."""

    purpose: Purpose
    model: str
    status: str
    usage: Usage | None
    cost_rub: Decimal | None
    latency_ms: int
    created_at: datetime  # When the call ended, not when the whole turn was recorded.


OnCall = Callable[[CallRecord], None]


def ignore_call(_: CallRecord) -> None:
    """Default for chats without a database: the call is still written to the log."""


class ModelCallRecorder:
    """Store calls in a session of their own, so metrics can never break an answer."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def save(
        self,
        chat_id: UUID,
        turn_id: UUID,
        attempt_id: UUID,
        group: str | None,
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
                        experiment_group=group,
                        purpose=record.purpose,
                        model=record.model,
                        status=record.status,
                        prompt_tokens=record.usage.prompt_tokens if record.usage else None,
                        cached_tokens=record.usage.cached_tokens if record.usage else None,
                        completion_tokens=(
                            record.usage.completion_tokens if record.usage else None
                        ),
                        cost_rub=record.cost_rub,
                        latency_ms=record.latency_ms,
                        created_at=record.created_at,
                    )
                    for record in records
                )
        except (SQLAlchemyError, OSError) as exc:
            logger.error('Failed to record model calls: %s', type(exc).__name__)
