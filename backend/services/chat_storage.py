from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models import Chat, ChatTurn
from services.chat import ChatServiceError, Reply
from services.memory import Turn

DEFAULT_TITLE = 'Новый чат'


@dataclass(frozen=True)
class Reservation:
    """What a turn needs to know about the chat it has just reserved."""

    revision: int
    summary: str | None
    summary_until: int
    summary_retry_revision: int
    turns: list[Turn]  # Only turns that the summary does not cover.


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
            chat = await self._owned_chat(owner_id, chat_id)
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
        self, owner_id: UUID, chat_id: UUID, turn_id: UUID, content: str, lease_seconds: float
    ) -> tuple[Chat, ChatTurn] | Reservation:
        """Reserve the chat for one turn, or return the turn if it is already saved."""
        now = datetime.now(UTC)
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            saved = await self._saved_turn(chat_id, turn_id, content)
            if saved is not None:
                return chat, saved
            if chat.pending_until is not None and chat.pending_until > now:
                raise ChatServiceError(
                    409,
                    'chat_busy',
                    'В этом чате уже готовится ответ. Повторите отправку, когда он появится.',
                )
            chat.pending_turn_id = turn_id
            chat.pending_until = now + timedelta(seconds=lease_seconds)
            turns = [
                Turn(turn.position, turn.user_content, turn.assistant_content)
                for turn in await self._history(chat_id, after=chat.summary_until_position)
            ]
            return Reservation(
                revision=chat.revision,
                summary=chat.summary,
                summary_until=chat.summary_until_position,
                summary_retry_revision=chat.summary_retry_revision,
                turns=turns,
            )

    async def finish_turn(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        reply: Reply,
        group: str | None,
        revision: int,
    ) -> tuple[Chat, ChatTurn]:
        """Save the answered turn and free the chat, unless the chat has moved on."""
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            saved = await self._saved_turn(chat_id, turn_id, content)
            if saved is not None:
                return chat, saved
            # Possible only when our lease expired and another turn was saved meanwhile.
            if chat.revision != revision:
                raise ChatServiceError(
                    409, 'chat_changed', 'В чате появилось новое сообщение. Повторите отправку.'
                )

            now = datetime.now(UTC)
            turn = ChatTurn(
                chat_id=chat_id,
                id=turn_id,
                position=revision + 1,
                user_content=content,
                assistant_content=reply.content,
                created_at=now,
                answer_model=reply.model,
                route_reason=reply.route_reason,
                is_fallback=reply.is_fallback,
                experiment_group=group,
            )
            self.session.add(turn)
            if revision == 0 and chat.title == DEFAULT_TITLE:
                chat.title = ' '.join(content.split())[:80]
            chat.revision = turn.position
            chat.updated_at = now
            chat.pending_turn_id = None
            chat.pending_until = None
        return chat, turn

    async def release_turn(self, chat_id: UUID, turn_id: UUID) -> None:
        """Free the chat after a failed turn without touching somebody else's lease."""
        async with self.session.begin():
            await self.session.execute(
                update(Chat)
                .where(Chat.id == chat_id, Chat.pending_turn_id == turn_id)
                .values(pending_turn_id=None, pending_until=None)
            )

    async def save_summary(
        self, chat_id: UUID, previous_until: int, until: int, summary: str
    ) -> bool:
        """Store a new summary unless another request has already moved its boundary."""
        async with self.session.begin():
            result = await self.session.execute(
                update(Chat)
                .where(Chat.id == chat_id, Chat.summary_until_position == previous_until)
                .values(summary=summary, summary_until_position=until)
            )
        return result.rowcount == 1

    async def postpone_summary(self, chat_id: UUID, retry_revision: int) -> None:
        async with self.session.begin():
            await self.session.execute(
                update(Chat)
                .where(Chat.id == chat_id)
                .values(summary_retry_revision=retry_revision)
            )

    async def rate(
        self, owner_id: UUID, chat_id: UUID, turn_id: UUID, rating: int | None
    ) -> None:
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

    async def _history(self, chat_id: UUID, after: int = 0) -> list[ChatTurn]:
        rows = await self.session.scalars(
            select(ChatTurn)
            .where(ChatTurn.chat_id == chat_id, ChatTurn.position > after)
            .order_by(ChatTurn.position)
        )
        return list(rows)

    async def _saved_turn(self, chat_id: UUID, turn_id: UUID, content: str) -> ChatTurn | None:
        turn = await self.session.get(ChatTurn, (chat_id, turn_id))
        if turn is not None and turn.user_content != content:
            raise ChatServiceError(409, 'turn_conflict', 'Этот запрос уже был отправлен.')
        return turn
