"""Shared setup for manual checks against the real Chad API. They spend the balance."""

from decimal import Decimal

from config import Settings, load_env_files, load_settings
from integrations.chad import ChadClient, Completion
from services.memory import Message
from services.pricing import cost_rub

TIMEOUT_SECONDS = 90


class Api:
    def __init__(self) -> None:
        load_env_files()
        self.settings: Settings = load_settings()
        if not (self.settings.chad_api_key and self.settings.chad_fast_model):
            raise SystemExit('Задайте CHAD_API_KEY и CHAD_FAST_MODEL в .env.')
        self._client = ChadClient(self.settings.chad_api_key, self.settings.chad_api_base_url)
        self.cost = Decimal(0)
        self.unpriced_calls = 0

    async def ask(self, model: str, messages: list[Message]) -> str:
        completion: Completion = await self._client.create_chat_completion(
            messages, model=model, timeout_seconds=TIMEOUT_SECONDS
        )
        cost = cost_rub(model, completion.usage)
        if cost is None:
            self.unpriced_calls += 1
        else:
            self.cost += cost
        return completion.content

    def print_cost(self) -> None:
        print(f'Стоимость: {self.cost:.2f} ₽, вызовов без цены: {self.unpriced_calls}')
