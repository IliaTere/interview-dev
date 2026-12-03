import logging
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from models import Chat, ChatTurn
from services.chat import ChatService, ChatServiceError
from services.chat_storage import ChatStorage, Reservation
from services.memory import apply_sliding_window

logger = logging.getLogger(__name__)


class ConversationService:
    """Run one turn: reserve the chat, ask the model, save the answer.

    The model is called between two short transactions, so a slow answer holds neither
    a row lock nor a database connection.
    """

    def __init__(self, storage: ChatStorage) -> None:
        self._storage = storage

    async def send(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        service: ChatService,
        *,
        memory_limit: int | None = None,
    ) -> tuple[Chat, ChatTurn]:
        started = await self._storage.begin_turn(
            owner_id, chat_id, turn_id, content, service.turn_lease_seconds
        )
        if not isinstance(started, Reservation):
            return started
        try:
            answer = await self._answer(started, content, service, memory_limit)
            return await self._storage.finish_turn(
                owner_id, chat_id, turn_id, content, answer, started.revision
            )
        except BaseException:  # Including cancellation: the chat must not stay busy.
            await self._release(chat_id, turn_id)
            raise

    async def _answer(
        self,
        reservation: Reservation,
        content: str,
        service: ChatService,
        memory_limit: int | None,
    ) -> str:
        history = []
        for turn in reservation.turns:
            history.extend(
                (
                    {'role': 'user', 'content': turn.user_content},
                    {'role': 'assistant', 'content': turn.assistant_content},
                )
            )
        history.append({'role': 'user', 'content': content})
        context = apply_sliding_window(history, memory_limit)
        answer = (await service.generate_reply(context)).strip()
        if not answer or '\0' in answer:
            raise ChatServiceError(502, 'invalid_reply', 'Получен некорректный ответ модели.')
        return answer

    async def _release(self, chat_id: UUID, turn_id: UUID) -> None:
        try:
            await self._storage.release_turn(chat_id, turn_id)
        except (SQLAlchemyError, OSError) as exc:
            # The lease expires by itself; the original error matters more to the user.
            logger.error('Failed to release chat lease: %s', type(exc).__name__)
