import logging
from dataclasses import replace
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from config import SUMMARY_RETRY_TURNS
from models import Chat, ChatTurn
from services.call_metrics import CallRecord, ModelCallRecorder, OnCall
from services.chat import ChatService, ChatServiceError
from services.chat_storage import ChatStorage, Reservation
from services.memory import (
    MemoryState,
    SummaryResult,
    prepare_context,
    prepare_raw_fallback,
)
from services.model_router import ModelMode

logger = logging.getLogger(__name__)


class ConversationSummarizer:
    def __init__(self, service: ChatService, on_call: OnCall) -> None:
        self._service = service
        self._on_call = on_call

    async def summarize(
        self, previous_summary: str, messages: list[dict[str, str]]
    ) -> SummaryResult:
        return await self._service.summarize(previous_summary, messages, on_call=self._on_call)


class ConversationService:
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
        *,
        memory_limit: int | None = None,
        model_mode: ModelMode = 'auto',
    ) -> tuple[Chat, ChatTurn]:
        attempt_id = uuid4()
        calls: list[CallRecord] = []
        started = await self._storage.begin_turn(
            owner_id,
            chat_id,
            turn_id,
            content,
            service.settings.turn_lease_seconds,
            memory_limit,
        )
        if not isinstance(started, Reservation):
            return started
        group = service.group_for(owner_id)
        try:
            history = [
                {'role': role, 'content': value}
                for turn in started.turns
                for role, value in (
                    ('user', turn.user_content),
                    ('assistant', turn.assistant_content),
                )
            ]
            history.append({'role': 'user', 'content': content})
            state = MemoryState(started.summary, started.summary_revision)
            try:
                if started.summary_retry_revision > started.revision:
                    prepared = prepare_raw_fallback(
                        history,
                        state=state,
                        token_budget=service.settings.context_token_budget,
                    )
                else:
                    prepared = await prepare_context(
                        history,
                        memory_limit=memory_limit,
                        state=state,
                        summarizer=ConversationSummarizer(service, calls.append),
                        token_budget=service.settings.context_token_budget,
                        recent_turns=service.settings.context_recent_turns,
                        summary_batch=service.settings.summary_batch,
                    )
            except (ChatServiceError, ValueError):
                prepared = prepare_raw_fallback(
                    history,
                    state=state,
                    token_budget=service.settings.context_token_budget,
                )
                await self._storage.postpone_summary(
                    chat_id, turn_id, started.revision + SUMMARY_RETRY_TURNS
                )

            if memory_limit is None and prepared.state.revision != started.summary_revision:
                saved = await self._storage.save_summary(
                    chat_id,
                    turn_id,
                    started.summary_revision,
                    prepared.state.revision,
                    prepared.state.summary,
                )
                if not saved:
                    raise ChatServiceError(
                        409,
                        'chat_changed',
                        'Чат изменился или время запроса истекло. Повторите отправку.',
                    )

            result = await service.generate_reply(
                prepared.messages,
                model_mode=model_mode,
                experiment_group=group,
                on_call=calls.append,
            )
            answer = result.content.strip()
            if not answer or '\0' in answer:
                raise ChatServiceError(502, 'invalid_reply', 'Получен некорректный ответ модели.')
            result = replace(result, content=answer)
            return await self._storage.finish_turn(
                owner_id,
                chat_id,
                turn_id,
                content,
                result,
                prepared.state,
                prepared.metadata,
                group,
                started.revision,
            )
        except BaseException:
            await self._release(chat_id, turn_id)
            raise
        finally:
            await self._recorder.save(chat_id, turn_id, attempt_id, group, calls)

    async def _release(self, chat_id: UUID, turn_id: UUID) -> None:
        try:
            await self._storage.release_turn(chat_id, turn_id)
        except (SQLAlchemyError, OSError) as exc:
            logger.error('Failed to release chat lease: %s', type(exc).__name__)
