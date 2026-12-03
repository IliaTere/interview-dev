from config import SUMMARY_TIMEOUT_SECONDS, Settings, load_settings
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
from services.summary import clean_summary, demo_summary, summary_messages


class ChatServiceError(Exception):
    """Application-level error with HTTP status and safe user-facing message."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


# Checked in order, so a subclass goes before its parent.
_SERVICE_ERRORS: tuple[tuple[type[ChadClientError], int, str, str], ...] = (
    (
        ChadAuthError,
        502,
        'chad_auth_error',
        'Ошибка авторизации в Chad API. Проверьте серверную переменную CHAD_API_KEY.',
    ),
    (
        ChadQuotaError,
        429,
        'chad_quota_exceeded',
        'Исчерпан лимит или баланс Chad API. Попробуйте позже или проверьте квоту аккаунта.',
    ),
    (
        ChadModelError,
        502,
        'chad_model_error',
        'Выбранная модель Chad недоступна. Проверьте CHAD_MODEL и список моделей в '
        'GET /api/v1/models.',
    ),
    (
        ChadContextError,
        413,
        'context_too_long',
        'Сообщение слишком длинное для модели. Сократите его и отправьте снова.',
    ),
    (
        ChadRejectedError,
        422,
        'request_rejected',
        'Модель не приняла запрос. Сократите или переформулируйте сообщение.',
    ),
    (
        ChadTimeoutError,
        504,
        'chad_timeout',
        'Превышено время ожидания ответа от Chad API. Попробуйте повторить запрос.',
    ),
    (
        ChadUnavailableError,
        503,
        'chad_unavailable',
        'Сервис Chad API временно недоступен. Попробуйте повторить запрос позже.',
    ),
)


def _to_service_error(exc: ChadClientError) -> ChatServiceError:
    for error_type, status_code, code, message in _SERVICE_ERRORS:
        if isinstance(exc, error_type):
            return ChatServiceError(status_code, code, message)
    raise exc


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

    async def generate_reply(self, context: list[Message]) -> str:
        if self._is_demo():
            return _generate_demo_reply(context)
        client = self._resolve_chad_client()
        try:
            completion = await client.create_chat_completion(
                context,
                model=self._settings.chad_model,
                timeout_seconds=self._settings.chad_timeout_seconds,
            )
        except ChadClientError as exc:
            raise _to_service_error(exc) from exc
        return completion.content

    async def summarize(self, previous: str | None, turns: list[Turn]) -> str | None:
        """Fold turns into the summary. None means "keep the old one": chat goes on without it."""
        if self._is_demo():
            return demo_summary(previous, turns)
        client = self._resolve_chad_client()
        try:
            completion = await client.create_chat_completion(
                summary_messages(previous, turns),
                model=self._settings.chad_fast_model or self._settings.chad_model,
                timeout_seconds=SUMMARY_TIMEOUT_SECONDS,
            )
        except ChadClientError:
            return None  # The client has already logged the reason.
        return clean_summary(completion.content)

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
