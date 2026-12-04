import logging
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from models import Chat, ChatTurn
from services.chat import ChatService, ChatServiceError
from services.chat_storage import ChatStorage, Reservation
from services.memory import SUMMARY_RETRY_TURNS, Turn, build_context, turns_to_compress
from services.model_calls import CallRecord, ModelCallRecorder, OnCall

logger = logging.getLogger(__name__)


class ConversationService:
    """Run one turn: reserve the chat, ask the model, save the answer.

    The model is called between two short transactions, so a slow answer holds neither
    a row lock nor a database connection.
    """

    def __init__(self, storage: ChatStorage, recorder: ModelCallRecorder) -> None:
        self._storage = storage
        self._recorder = recorder

    async def send(
        self,
        owner_id: UUID,
        chat_id: UUID,
        turn_id: UUID,
        content: str,
        service: ChatService,
    ) -> tuple[Chat, ChatTurn]:
        group = service.group_for(owner_id)
        started = await self._storage.begin_turn(
            owner_id, chat_id, turn_id, content, service.turn_lease_seconds
        )
        if not isinstance(started, Reservation):
            return started
        calls: list[CallRecord] = []
        try:
            summary, turns = await self._remember(chat_id, started, service, calls.append)
            reply = await service.generate_reply(
                build_context(summary, turns, content), group=group, on_call=calls.append
            )
            if not reply.content or '\0' in reply.content:
                raise ChatServiceError(502, 'invalid_reply', 'Получен некорректный ответ модели.')
            return await self._storage.finish_turn(
                owner_id, chat_id, turn_id, content, reply, group, started.revision
            )
        except BaseException:  # Including cancellation: the chat must not stay busy.
            await self._release(chat_id, turn_id)
            raise
        finally:
            await self._recorder.save(chat_id, turn_id, uuid4(), group, calls)

    async def _remember(
        self, chat_id: UUID, reservation: Reservation, service: ChatService, on_call: OnCall
    ) -> tuple[str | None, list[Turn]]:
        """Move old turns into the summary when needed; on failure keep what we had."""
        unchanged = reservation.summary, reservation.turns
        if reservation.revision < reservation.summary_retry_revision:
            return unchanged
        batch = turns_to_compress(reservation.turns)
        if not batch:
            return unchanged
        summary = await service.summarize(reservation.summary, batch, on_call=on_call)
        if summary is None:
            retry_revision = reservation.revision + SUMMARY_RETRY_TURNS
            await self._storage.postpone_summary(chat_id, retry_revision)
            return unchanged
        # Saved before the answer, so paid work is not lost if the answer fails.
        is_saved = await self._storage.save_summary(
            chat_id, reservation.summary_until, batch[-1].position, summary
        )
        return (summary, reservation.turns[len(batch) :]) if is_saved else unchanged

    async def _release(self, chat_id: UUID, turn_id: UUID) -> None:
        try:
            await self._storage.release_turn(chat_id, turn_id)
        except (SQLAlchemyError, OSError) as exc:
            # The lease expires by itself; the original error matters more to the user.
            logger.error('Failed to release chat lease: %s', type(exc).__name__)
