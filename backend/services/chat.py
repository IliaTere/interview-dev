import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID

from config import CLASSIFY_TIMEOUT_SECONDS, SUMMARY_TIMEOUT_SECONDS, Settings, load_settings
from integrations.chad import (
    ChadAuthError,
    ChadClient,
    ChadClientError,
    ChadContextError,
    ChadModelError,
    ChadQuotaError,
    ChadRejectedError,
    ChadTimeoutError,
    ChadUnavailableError,
)
from services.memory import Message, Turn
from services.model_calls import CallRecord, OnCall, Purpose, ignore_call
from services.pricing import cost_rub
from services.routing import (
    LONG_INPUT_CHARS,
    classifier_messages,
    experiment_group,
    parse_complexity,
)
from services.summary import clean_summary, demo_summary, summary_messages

logger = logging.getLogger(__name__)


class ChatServiceError(Exception):
    """Application-level error with HTTP status and safe user-facing message."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Reply:
    """An answer together with how it was obtained."""

    content: str
    model: str
    route_reason: str
    is_fallback: bool = False


@dataclass(frozen=True)
class Route:
    """Chosen model, why it was chosen and who may step in if it is down."""

    model: str
    reason: str
    fallback: str | None = None


# Another model can help only when the chosen one is down, missing or too slow.
_FALLBACK_ERRORS = (ChadUnavailableError, ChadModelError)


# Error, status in metrics, HTTP status, code and text for the user.
# Checked in order, so a subclass goes before its parent.
_CHAD_ERRORS: tuple[tuple[type[ChadClientError], str, int, str, str], ...] = (
    (
        ChadAuthError,
        'auth',
        502,
        'chad_auth_error',
        'Ошибка авторизации в Chad API. Проверьте серверную переменную CHAD_API_KEY.',
    ),
    (
        ChadQuotaError,
        'quota',
        429,
        'chad_quota_exceeded',
        'Исчерпан лимит или баланс Chad API. Попробуйте позже или проверьте квоту аккаунта.',
    ),
    (
        ChadModelError,
        'model',
        502,
        'chad_model_error',
        'Выбранная модель Chad недоступна. Проверьте CHAD_MODEL и список моделей в '
        'GET /api/v1/models.',
    ),
    (
        ChadContextError,
        'context',
        413,
        'context_too_long',
        'Сообщение слишком длинное для модели. Сократите его и отправьте снова.',
    ),
    (
        ChadRejectedError,
        'rejected',
        422,
        'request_rejected',
        'Модель не приняла запрос. Сократите или переформулируйте сообщение.',
    ),
    (
        ChadTimeoutError,
        'timeout',
        504,
        'chad_timeout',
        'Превышено время ожидания ответа от Chad API. Попробуйте повторить запрос.',
    ),
    (
        ChadUnavailableError,
        'unavailable',
        503,
        'chad_unavailable',
        'Сервис Chad API временно недоступен. Попробуйте повторить запрос позже.',
    ),
)


def _to_service_error(exc: ChadClientError) -> ChatServiceError:
    for error_type, _, status_code, code, message in _CHAD_ERRORS:
        if isinstance(exc, error_type):
            return ChatServiceError(status_code, code, message)
    raise exc


def _call_status(exc: ChadClientError) -> str:
    for error_type, status, *_ in _CHAD_ERRORS:
        if isinstance(exc, error_type):
            return status
    return 'unavailable'


def _truncate_preview(text: str, max_length: int = 80) -> str:
    if len(text) <= max_length:
        return text
    return f'{text[: max_length - 1]}…'


def _generate_demo_reply(messages: list[dict[str, str]]) -> str:
    user_messages = [m['content'] for m in messages if m['role'] == 'user']
    last_user = user_messages[-1]

    if len(user_messages) == 1:
        return (
            f'[Demo] Вы написали: «{last_user}». Это локальный демо-ответ без обращения к '
            'внешнему API. Задайте уточнение — история диалога будет передана на следующем ходе.'
        )

    dialogue_size = sum(m['role'] != 'system' for m in messages)
    prev_user = _truncate_preview(user_messages[-2])
    return (
        f'[Demo] Получено уточнение (ход {len(user_messages)}, сообщений в контексте: '
        f'{dialogue_size}): «{last_user}». Предыдущий вопрос в контексте: «{prev_user}».'
    )


class ChatService:
    """Orchestrates demo and Chad chat completion flows."""

    def __init__(
        self,
        settings: Settings | None = None,
        chad_client: ChadClient | None = None,
    ) -> None:
        self._settings = settings if settings is not None else load_settings()
        self._chad_client = chad_client

    @property
    def turn_lease_seconds(self) -> float:
        return self._settings.turn_lease_seconds

    async def generate_reply(
        self, context: list[Message], *, group: str | None = None, on_call: OnCall = ignore_call
    ) -> Reply:
        if self._is_demo():
            return Reply(_generate_demo_reply(context), model='demo', route_reason='demo')
        route = await self._choose_route(context, group, on_call)
        try:
            try:
                content = await self._answer(route.model, context, on_call)
                return Reply(content, route.model, route.reason)
            except _FALLBACK_ERRORS:
                if route.fallback is None:
                    raise
                content = await self._answer(route.fallback, context, on_call)
                return Reply(content, route.fallback, route.reason, is_fallback=True)
        except ChadClientError as exc:
            raise _to_service_error(exc) from exc

    def group_for(self, user_id: UUID) -> str | None:
        """Experiment group of a user; None while there is nothing to compare."""
        if self._is_demo() or not self._settings.chad_fast_model:
            return None
        return experiment_group(user_id, self._settings.chad_control_percent)

    async def _choose_route(
        self, context: list[Message], group: str | None, on_call: OnCall
    ) -> Route:
        """Use the fast model only for a confident SIMPLE; any doubt means the strong one."""
        strong, fast = self._settings.chad_model, self._settings.chad_fast_model
        if not fast:
            return Route(strong, 'disabled')
        if group == 'control' or self._settings.chad_control_percent == 100:
            return Route(strong, 'control')
        if len(context[-1]['content']) > LONG_INPUT_CHARS:
            return Route(strong, 'long_input', fallback=fast)
        try:
            complexity = await self._call(
                'classify',
                fast,
                classifier_messages(context),
                CLASSIFY_TIMEOUT_SECONDS,
                on_call,
                parse=parse_complexity,
            )
        except ChadClientError:
            complexity = None
        if complexity == 'simple':
            return Route(fast, 'simple', fallback=strong)
        return Route(strong, complexity or 'classifier_error', fallback=fast)

    async def _answer(self, model: str, context: list[Message], on_call: OnCall) -> str:
        timeout_seconds = self._settings.chad_timeout_seconds
        return await self._call('answer', model, context, timeout_seconds, on_call)

    async def summarize(
        self, previous: str | None, turns: list[Turn], *, on_call: OnCall = ignore_call
    ) -> str | None:
        """Fold turns into the summary. None means "keep the old one": chat goes on without it."""
        if self._is_demo():
            return demo_summary(previous, turns)
        try:
            return await self._call(
                'summary',
                self._settings.chad_fast_model or self._settings.chad_model,
                summary_messages(previous, turns),
                SUMMARY_TIMEOUT_SECONDS,
                on_call,
                parse=clean_summary,
            )
        except ChadClientError:
            return None  # The failed call is already logged and recorded.

    async def _call(
        self,
        purpose: Purpose,
        model: str,
        messages: list[Message],
        timeout_seconds: float,
        on_call: OnCall,
        parse: Callable[[str], str | None] = str,
    ) -> str | None:
        """Make one model call and report it. An answer `parse` rejects is billed but useless."""
        client = self._resolve_chad_client()
        status, usage = 'cancelled', None
        started = monotonic()
        try:
            completion = await client.create_chat_completion(
                messages, model=model, timeout_seconds=timeout_seconds
            )
            usage = completion.usage
            parsed = parse(completion.content)
            status = 'ok' if parsed is not None else 'invalid'
            return parsed
        except ChadClientError as exc:
            status, usage = _call_status(exc), exc.usage
            raise
        finally:
            record = CallRecord(
                purpose=purpose,
                model=model,
                status=status,
                usage=usage,
                cost_rub=cost_rub(model, usage),
                latency_ms=round((monotonic() - started) * 1000),
                created_at=datetime.now(UTC),
            )
            logger.info(
                'model_call purpose=%s model=%s status=%s latency_ms=%s cost_rub=%s',
                record.purpose,
                record.model,
                record.status,
                record.latency_ms,
                record.cost_rub,
            )
            on_call(record)

    def _is_demo(self) -> bool:
        mode = self._settings.chat_mode
        if mode not in ('demo', 'chad'):
            raise ChatServiceError(
                500,
                'configuration_error',
                'Некорректное значение CHAT_MODE. Допустимые режимы: demo и chad.',
            )
        return mode == 'demo'

    def _resolve_chad_client(self) -> ChadClient:
        if not self._settings.chad_api_key:
            raise ChatServiceError(
                500,
                'configuration_error',
                'Режим Chad не настроен: не задана серверная переменная CHAD_API_KEY.',
            )

        if not self._settings.chad_model:
            raise ChatServiceError(
                500,
                'configuration_error',
                'Режим Chad не настроен: не задана серверная переменная CHAD_MODEL.',
            )

        if self._chad_client is not None:
            return self._chad_client

        return ChadClient(
            api_key=self._settings.chad_api_key,
            base_url=self._settings.chad_api_base_url,
        )
