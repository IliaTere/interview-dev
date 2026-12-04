import math
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_CHAD_API_BASE_URL = 'https://ask.chadgpt.ru/api/v1'
DEFAULT_CHAD_TIMEOUT_SECONDS = '30'
CLASSIFY_TIMEOUT_SECONDS = 5
SUMMARY_TIMEOUT_SECONDS = 15
MAX_ANSWER_ATTEMPTS = 2
LEASE_MARGIN_SECONDS = 10
DEFAULT_CONTROL_PERCENT = 50


@dataclass(frozen=True)
class Settings:
    chat_mode: str
    chad_api_key: str
    chad_model: str
    chad_api_base_url: str
    chad_timeout_seconds: float
    chad_fast_model: str = ''
    chad_control_percent: int = DEFAULT_CONTROL_PERCENT

    @property
    def turn_lease_seconds(self) -> float:
        """Longest time one turn may take: every model call timing out, plus a margin."""
        return (
            CLASSIFY_TIMEOUT_SECONDS
            + SUMMARY_TIMEOUT_SECONDS
            + MAX_ANSWER_ATTEMPTS * self.chad_timeout_seconds
            + LEASE_MARGIN_SECONDS
        )


def load_env_files() -> None:
    """Load local .env files once at process startup without overriding shell env."""
    backend_dir = Path(__file__).resolve().parent
    repo_root = backend_dir.parent
    for env_path in (backend_dir / '.env', repo_root / '.env'):
        if env_path.is_file():
            load_dotenv(env_path, override=False)


def _parse_timeout(raw_value: str) -> float:
    try:
        timeout = float(raw_value)
    except ValueError as exc:
        raise ValueError(
            'Некорректное значение CHAD_TIMEOUT_SECONDS: ожидается положительное число.'
        ) from exc

    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(
            'Некорректное значение CHAD_TIMEOUT_SECONDS: таймаут должен быть больше нуля.'
        )

    return timeout


def _parse_control_percent(raw_value: str) -> int:
    try:
        percent = int(raw_value)
    except ValueError:
        percent = -1
    if not 0 <= percent <= 100:
        raise ValueError(
            'Некорректное значение CHAD_CONTROL_PERCENT: ожидается целое число от 0 до 100.'
        )
    return percent


def load_settings() -> Settings:
    """Build immutable settings from current process environment variables."""
    chat_mode = os.environ.get('CHAT_MODE', 'demo').strip().lower()
    chad_api_key = os.environ.get('CHAD_API_KEY', '').strip()
    chad_model = os.environ.get('CHAD_MODEL', '').strip()
    chad_api_base_url = (
        os.environ.get('CHAD_API_BASE_URL', DEFAULT_CHAD_API_BASE_URL).strip().rstrip('/')
        or DEFAULT_CHAD_API_BASE_URL
    )
    raw_timeout = os.environ.get('CHAD_TIMEOUT_SECONDS', DEFAULT_CHAD_TIMEOUT_SECONDS).strip()
    chad_timeout_seconds = _parse_timeout(raw_timeout or DEFAULT_CHAD_TIMEOUT_SECONDS)

    return Settings(
        chat_mode=chat_mode,
        chad_api_key=chad_api_key,
        chad_model=chad_model,
        chad_api_base_url=chad_api_base_url,
        chad_timeout_seconds=chad_timeout_seconds,
        chad_fast_model=os.environ.get('CHAD_FAST_MODEL', '').strip(),
        chad_control_percent=_parse_control_percent(
            os.environ.get('CHAD_CONTROL_PERCENT', '').strip() or str(DEFAULT_CONTROL_PERCENT)
        ),
    )
