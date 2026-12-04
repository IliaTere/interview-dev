import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Usage:
    """Tokens billed for one call; `cached_tokens` are a part of `prompt_tokens`."""

    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int


class ChadClientError(Exception):
    """Base error raised when calling the Chad API fails."""

    # Set when the call was billed although its answer is unusable.
    usage: Usage | None = None


class ChadAuthError(ChadClientError):
    """Authentication or permission failure on Chad API."""


class ChadQuotaError(ChadClientError):
    """Quota or rate-limit failure on Chad API."""


class ChadModelError(ChadClientError):
    """Configured model is unavailable or not found in Chad API."""


class ChadContextError(ChadClientError):
    """Messages do not fit the model's context window; repeating the call is useless."""


class ChadRejectedError(ChadClientError):
    """Request refused without a reason; Chad also answers so when the context is too long."""


class ChadUnavailableError(ChadClientError):
    """Upstream Chad API failure, network failure, or malformed payload."""


class ChadTimeoutError(ChadUnavailableError):
    """Timeout waiting for response from Chad API."""


@dataclass(frozen=True)
class Completion:
    content: str
    usage: Usage | None


@dataclass(frozen=True)
class ErrorMeta:
    type: str | None = None
    param: str | None = None
    code: str | None = None


def _extract_error_meta(response: httpx.Response) -> ErrorMeta:
    """Read only safe error classification fields from a JSON response."""
    try:
        payload = response.json()
    except ValueError:
        return ErrorMeta()

    error_obj = payload.get('error') if isinstance(payload, dict) else None
    if not isinstance(error_obj, dict):
        return ErrorMeta()

    fields = {name: error_obj.get(name) for name in ('type', 'param', 'code')}
    return ErrorMeta(**{k: v for k, v in fields.items() if isinstance(v, str)})


def _extract_usage(payload: Any) -> Usage | None:
    """Read token usage; incomplete data is treated as missing rather than as zero."""
    usage = payload.get('usage') if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None
    prompt, completion = usage.get('prompt_tokens'), usage.get('completion_tokens')
    if not isinstance(prompt, int) or not isinstance(completion, int):
        return None
    details = usage.get('prompt_tokens_details')
    cached = details.get('cached_tokens') if isinstance(details, dict) else None
    return Usage(prompt, cached if isinstance(cached, int) else 0, completion)


def _extract_reply_content(payload: Any) -> str:
    """Validate and extract choices[0].message.content from a Chad completion payload."""
    if not isinstance(payload, dict):
        raise ChadUnavailableError('Unexpected response structure from Chad API.')

    choices = payload.get('choices')
    if not isinstance(choices, list) or not choices:
        raise ChadUnavailableError('Missing choices in Chad API response.')

    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise ChadUnavailableError('Invalid choice item in Chad API response.')

    message = first_choice.get('message')
    if not isinstance(message, dict):
        raise ChadUnavailableError('Missing message in Chad API response.')

    content = message.get('content')
    if not isinstance(content, str) or not content.strip():
        raise ChadUnavailableError('Empty completion content in Chad API response.')

    return content.strip()


class ChadClient:
    """Async HTTP client for Chad OpenAI-compatible chat completions."""

    def __init__(
        self,
        api_key: str,
        base_url: str = 'https://ask.chadgpt.ru/api/v1',
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip('/')
        self._transport = transport

    async def create_chat_completion(
        self, messages: list[dict[str, str]], *, model: str, timeout_seconds: float
    ) -> Completion:
        url = f'{self._base_url}/chat/completions'
        headers = {
            'Authorization': f'Bearer {self._api_key}',
            'Content-Type': 'application/json',
        }
        body = {
            'model': model,
            'messages': messages,
            'stream': False,
        }

        try:
            # httpx limits only pauses between bytes, the outer timeout limits the whole call.
            async with (
                asyncio.timeout(timeout_seconds),
                httpx.AsyncClient(timeout=timeout_seconds, transport=self._transport) as client,
            ):
                response = await client.post(url, json=body, headers=headers)
        except (TimeoutError, httpx.TimeoutException) as exc:
            logger.warning('Chad API request timed out', extra={'timeout_s': timeout_seconds})
            raise ChadTimeoutError('Chad API request timed out.') from exc
        except httpx.RequestError as exc:
            logger.warning('Chad API request failed', extra={'error_kind': type(exc).__name__})
            raise ChadUnavailableError('Failed to connect to Chad API.') from exc

        if response.status_code != 200:
            self._raise_for_error_status(response)

        try:
            payload = response.json()
        except ValueError as exc:
            logger.warning('Chad API returned non-JSON 200 response')
            raise ChadUnavailableError('Invalid JSON received from Chad API.') from exc

        usage = _extract_usage(payload)
        try:
            return Completion(_extract_reply_content(payload), usage)
        except ChadUnavailableError as exc:
            exc.usage = usage
            raise

    def _raise_for_error_status(self, response: httpx.Response) -> None:
        status_code = response.status_code
        error = _extract_error_meta(response)
        logger.warning(
            'Chad API returned error status',
            extra={'status_code': status_code, 'error_type': error.type},
        )

        if status_code in (401, 403):
            raise ChadAuthError('Chad API authentication failed.')

        if status_code == 429 or error.type == 'insufficient_quota':
            raise ChadQuotaError('Chad API quota exceeded.')

        if status_code == 404 or (
            status_code in (400, 422)
            and (error.param == 'model' or error.type == 'model_not_found')
        ):
            raise ChadModelError('Chad model is unavailable.')

        if status_code == 413 or 'context_length_exceeded' in (error.code, error.type):
            raise ChadContextError('Messages exceed the model context window.')

        if status_code in (400, 422):
            raise ChadRejectedError('Chad API rejected the request.')

        raise ChadUnavailableError(f'Chad API error status {status_code}.')
