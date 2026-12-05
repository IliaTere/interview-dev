from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models import Chat, ChatTurn
from services.chat import ChatServiceError, GenerationResult
from services.memory import MemoryMetadata, MemoryState

DEFAULT_TITLE = 'Новый чат'


@dataclass(frozen=True)
class Reservation:
    revision: int
    summary: str
    summary_revision: int
    summary_retry_revision: int
    turns: list[ChatTurn]


class ChatStorage:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_chats(self, owner_id: UUID) -> list[Chat]:
        async with self.session.begin():
            rows = await self.session.scalars(
                select(Chat)
                .where(Chat.owner_id == owner_id, Chat.deleted_at.is_(None))
                .order_by(Chat.updated_at.desc(), Chat.id)
            )
            return list(rows)

    async def create(self, owner_id: UUID, chat_id: UUID) -> Chat:
        async with self.session.begin():
            await self.session.execute(
                insert(Chat)
                .values(id=chat_id, owner_id=owner_id, title=DEFAULT_TITLE)
                .on_conflict_do_nothing(index_elements=[Chat.id])
            )
            return await self._owned_chat(owner_id, chat_id)

    async def get(self, owner_id: UUID, chat_id: UUID) -> tuple[Chat, list[ChatTurn]]:
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            return chat, await self._history(chat.id)

    async def rename(self, owner_id: UUID, chat_id: UUID, title: str) -> Chat:
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            chat.title = title
            chat.updated_at = datetime.now(UTC)
        return chat

    async def delete(self, owner_id: UUID, chat_id: UUID) -> None:
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            chat.deleted_at = datetime.now(UTC)

    async def begin_turn(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        lease_seconds: float,
        memory_limit: int | None = None,
    ) -> Reservation | tuple[Chat, ChatTurn]:
        now = datetime.now(UTC)
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            existing = await self._turn_by_id(chat_id, turn_id)
            if existing is not None:
                self._validate_existing(existing, content)
                return chat, existing
            if chat.pending_until is not None and chat.pending_until > now:
                raise ChatServiceError(
                    409,
                    'chat_busy',
                    'В этом чате уже готовится ответ. Дождитесь его и повторите отправку.',
                )
            chat.pending_turn_id = turn_id
            chat.pending_until = now + timedelta(seconds=lease_seconds)
            turns = (
                await self._history_since(chat_id, chat.summary_revision)
                if memory_limit is None
                else await self._recent_history(chat_id, (memory_limit + 1) // 2)
            )
            return Reservation(
                revision=chat.revision,
                summary=chat.memory_summary,
                summary_revision=chat.summary_revision,
                summary_retry_revision=chat.summary_retry_revision,
                turns=turns,
            )

    async def finish_turn(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        result: GenerationResult,
        memory: MemoryState,
        memory_metadata: MemoryMetadata,
        experiment_group: str | None,
        revision: int,
    ) -> tuple[Chat, ChatTurn]:
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            existing = await self._turn_by_id(chat_id, turn_id)
            if existing is not None:
                self._validate_existing(existing, content)
                return chat, existing
            now = datetime.now(UTC)
            if (
                chat.revision != revision
                or chat.pending_turn_id != turn_id
                or chat.pending_until is None
                or chat.pending_until <= now
            ):
                raise ChatServiceError(
                    409,
                    'chat_changed',
                    'Чат изменился или время запроса истекло. Повторите отправку.',
                )
            turn = ChatTurn(
                chat_id=chat_id,
                id=turn_id,
                position=revision + 1,
                user_content=content,
                assistant_content=result.content,
                generation=result.as_dict(memory_metadata, include_summary=False),
                created_at=now,
                answer_model=result.model,
                route_reason=result.route_reason,
                is_fallback=result.is_fallback,
                experiment_group=experiment_group,
            )
            self.session.add(turn)
            if revision == 0 and chat.title == DEFAULT_TITLE:
                chat.title = ' '.join(content.split())[:80]
            chat.revision = turn.position
            chat.memory_summary = memory.summary
            chat.summary_revision = memory.revision
            chat.updated_at = now
            chat.pending_turn_id = None
            chat.pending_until = None
        return chat, turn

    async def release_turn(self, chat_id: UUID, turn_id: UUID) -> None:
        async with self.session.begin():
            await self.session.execute(
                update(Chat)
                .where(Chat.id == chat_id, Chat.pending_turn_id == turn_id)
                .values(pending_turn_id=None, pending_until=None)
            )

    async def save_summary(
        self,
        chat_id: UUID,
        turn_id: UUID,
        previous_revision: int,
        revision: int,
        summary: str,
    ) -> bool:
        async with self.session.begin():
            result = await self.session.execute(
                update(Chat)
                .where(
                    Chat.id == chat_id,
                    Chat.pending_turn_id == turn_id,
                    Chat.pending_until > datetime.now(UTC),
                    Chat.summary_revision == previous_revision,
                )
                .values(
                    memory_summary=summary,
                    summary_revision=revision,
                    summary_retry_revision=0,
                )
            )
        return result.rowcount == 1

    async def postpone_summary(self, chat_id: UUID, turn_id: UUID, retry_revision: int) -> None:
        async with self.session.begin():
            await self.session.execute(
                update(Chat)
                .where(Chat.id == chat_id, Chat.pending_turn_id == turn_id)
                .values(summary_retry_revision=retry_revision)
            )

    async def rate(self, owner_id: UUID, chat_id: UUID, turn_id: UUID, rating: int | None) -> None:
        async with self.session.begin():
            await self._owned_chat(owner_id, chat_id)
            turn = await self.session.get(ChatTurn, (chat_id, turn_id))
            if turn is None:
                raise ChatServiceError(404, 'turn_not_found', 'Сообщение не найдено.')
            turn.rating = rating

    async def _owned_chat(self, owner_id: UUID, chat_id: UUID, *, lock: bool = False) -> Chat:
        statement = select(Chat).where(
            Chat.id == chat_id, Chat.owner_id == owner_id, Chat.deleted_at.is_(None)
        )
        if lock:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        chat = await self.session.scalar(statement)
        if chat is None:
            raise ChatServiceError(404, 'chat_not_found', 'Чат не найден.')
        return chat

    async def _history(self, chat_id: UUID) -> list[ChatTurn]:
        rows = await self.session.scalars(
            select(ChatTurn).where(ChatTurn.chat_id == chat_id).order_by(ChatTurn.position)
        )
        return list(rows)

    async def _history_since(self, chat_id: UUID, revision: int) -> list[ChatTurn]:
        rows = await self.session.scalars(
            select(ChatTurn)
            .where(ChatTurn.chat_id == chat_id, ChatTurn.position > revision)
            .order_by(ChatTurn.position)
        )
        return list(rows)

    async def _recent_history(self, chat_id: UUID, limit: int) -> list[ChatTurn]:
        rows = await self.session.scalars(
            select(ChatTurn)
            .where(ChatTurn.chat_id == chat_id)
            .order_by(ChatTurn.position.desc())
            .limit(limit)
        )
        return list(reversed(list(rows)))

    async def _turn_by_id(self, chat_id: UUID, turn_id: UUID) -> ChatTurn | None:
        return await self.session.scalar(
            select(ChatTurn).where(ChatTurn.chat_id == chat_id, ChatTurn.id == turn_id)
        )

    @staticmethod
    def _validate_existing(turn: ChatTurn, content: str) -> None:
        if turn.user_content != content:
            raise ChatServiceError(409, 'turn_conflict', 'Этот запрос уже был отправлен.')
