from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = 'users'

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(Text)


class AccountSession(Base):
    __tablename__ = 'account_sessions'

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Chat(Base):
    __tablename__ = 'chats'
    __table_args__ = (Index('ix_chats_owner_updated', 'owner_id', 'updated_at'),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    title: Mapped[str] = mapped_column(String(80))
    revision: Mapped[int] = mapped_column(server_default='0')
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Summary covers turns up to and including this position; the turns themselves stay.
    summary: Mapped[str | None] = mapped_column(Text)
    summary_until_position: Mapped[int] = mapped_column(server_default='0')
    # After a failed summary: the revision from which it may be tried again.
    summary_retry_revision: Mapped[int] = mapped_column(server_default='0')
    # Lease of the turn being answered now; an expired lease is free to take.
    pending_turn_id: Mapped[UUID | None]
    pending_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChatTurn(Base):
    __tablename__ = 'chat_turns'
    __table_args__ = (
        UniqueConstraint('chat_id', 'position', name='uq_chat_turn_position'),
        CheckConstraint('rating IN (1, -1)', name='ck_chat_turn_rating'),
    )

    chat_id: Mapped[UUID] = mapped_column(
        ForeignKey('chats.id', ondelete='CASCADE'), primary_key=True
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int]
    user_content: Mapped[str] = mapped_column(Text)
    assistant_content: Mapped[str] = mapped_column(Text)
    # Unknown for turns saved before these columns appeared.
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    answer_model: Mapped[str | None] = mapped_column(String(100))
    route_reason: Mapped[str | None] = mapped_column(String(16))
    is_fallback: Mapped[bool | None]
    experiment_group: Mapped[str | None] = mapped_column(String(16))
    rating: Mapped[int | None] = mapped_column(SmallInteger)


class ModelCall(Base):
    """One paid call to a model, successful or not. Message text is never stored here."""

    __tablename__ = 'model_calls'
    __table_args__ = (
        Index('ix_model_calls_chat_id', 'chat_id'),
        Index('ix_model_calls_created_at', 'created_at'),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    chat_id: Mapped[UUID] = mapped_column(ForeignKey('chats.id', ondelete='CASCADE'))
    # Not a foreign key: a call can be paid for while its turn is never saved.
    turn_id: Mapped[UUID]
    # One HTTP request; a retry of the same turn gets a new one.
    attempt_id: Mapped[UUID]
    experiment_group: Mapped[str | None] = mapped_column(String(16))
    purpose: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16))
    prompt_tokens: Mapped[int | None]
    cached_tokens: Mapped[int | None]
    completion_tokens: Mapped[int | None]
    cost_rub: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
