from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from models import Chat, ChatTurn
from services.chat import ChatService, ChatServiceError
from services.memory import MemoryState, prepare_context
from services.model_router import ModelMode

DEFAULT_TITLE = 'Новый чат'
MAX_GENERATION_ATTEMPTS = 2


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

    async def send(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        service: ChatService,
        *,
        memory_limit: int | None = None,
        model_mode: ModelMode = 'auto',
    ) -> tuple[Chat, list[ChatTurn]]:
        for attempt in range(MAX_GENERATION_ATTEMPTS):
            chat, turns, already_saved = await self._send_snapshot(
                owner_id, chat_id, turn_id, content, memory_limit
            )
            if already_saved:
                return chat, turns
            revision = chat.revision
            history = self._turn_messages(turns)
            history.append({'role': 'user', 'content': content})
            state = MemoryState(chat.memory_summary, chat.summary_revision)
            prepared = await prepare_context(
                history,
                memory_limit=memory_limit,
                state=state,
                summarizer=service,
                token_budget=service.settings.context_token_budget,
                recent_turns=service.settings.context_recent_turns,
                summary_batch=service.settings.summary_batch,
            )
            result = await service.generate_reply(prepared.messages, model_mode=model_mode)
            answer = result.content.strip()
            if not answer or '\0' in answer:
                raise ChatServiceError(502, 'invalid_reply', 'Получен некорректный ответ модели.')

            async with self.session.begin():
                chat = await self._owned_chat(owner_id, chat_id, lock=True)
                existing = await self._turn_by_id(chat_id, turn_id)
                if existing is not None:
                    self._validate_existing(existing, content)
                    return chat, await self._history(chat_id)
                if chat.revision != revision:
                    if attempt + 1 == MAX_GENERATION_ATTEMPTS:
                        raise ChatServiceError(
                            409,
                            'chat_changed',
                            'В чате появилось новое сообщение. Повторите отправку.',
                        )
                    continue

                turn = ChatTurn(
                    chat_id=chat_id,
                    id=turn_id,
                    position=revision + 1,
                    user_content=content,
                    assistant_content=answer,
                    generation=result.as_dict(prepared.metadata, include_summary=False),
                )
                self.session.add(turn)
                if revision == 0 and chat.title == DEFAULT_TITLE:
                    chat.title = ' '.join(content.split())[:80]
                if memory_limit is None:
                    chat.memory_summary = prepared.state.summary
                    chat.summary_revision = prepared.state.revision
                chat.revision = turn.position
                chat.updated_at = datetime.now(UTC)
                turns = await self._history(chat_id)
            return chat, turns

        raise ChatServiceError(409, 'chat_changed', 'Не удалось сохранить ход. Повторите отправку.')

    async def _send_snapshot(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        memory_limit: int | None,
    ) -> tuple[Chat, list[ChatTurn], bool]:
        async with self.session.begin():
            chat = await self._owned_chat(owner_id, chat_id, lock=True)
            existing = await self._turn_by_id(chat_id, turn_id)
            if existing is not None:
                self._validate_existing(existing, content)
                return chat, await self._history(chat_id), True
            if memory_limit is None:
                turns = await self._history_since(chat_id, chat.summary_revision)
            else:
                turns = await self._recent_history(chat_id, (memory_limit + 1) // 2)
            return chat, turns, False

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
    def _turn_messages(turns: list[ChatTurn]) -> list[dict[str, str]]:
        return [
            {'role': role, 'content': content}
            for turn in turns
            for role, content in (
                ('user', turn.user_content),
                ('assistant', turn.assistant_content),
            )
        ]

    @staticmethod
    def _validate_existing(turn: ChatTurn, content: str) -> None:
        if turn.user_content != content:
            raise ChatServiceError(409, 'turn_conflict', 'Этот запрос уже был отправлен.')
