import hashlib
import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

ModelMode = Literal['auto', 'default']
EXPERIMENT = 'optimal-model-v1'


def experiment_group(user_id: UUID, control_percent: int) -> Literal['control', 'router']:
    digest = hashlib.sha256(f'{EXPERIMENT}:{user_id}'.encode()).hexdigest()
    return 'control' if int(digest, 16) % 100 < control_percent else 'router'


_CODE_PATTERN = re.compile(
    r'```|`[^`\n]+`|\btraceback\b|\bstack trace\b|\bexception\b'
    r'|\b(?:def|function)\s+[A-Za-z_]\w*\s*\(|\bclass\s+[A-Za-z_]\w*'
    r'|\bSQL\b|\bselect\b.+\bfrom\b',
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_COMPLEX_PATTERN = re.compile(
    r'архитектур|оптимизир|проанализир|сравни|сравнение|докаж|рассужд|отлад|рефактор'
    r'|не работает|алгоритм|план миграции|trade-?off|\bdebug\b|\brefactor\b|\barchitecture\b',
    re.IGNORECASE,
)
_LIST_ITEM_PATTERN = re.compile(r'^\s*(?:\d+[.)]|[-*])\s+', re.MULTILINE)


@dataclass(frozen=True)
class RouteDecision:
    model: str
    reason: str


class ModelRouter:
    def __init__(self, default_model: str, fast_model: str = '') -> None:
        self.default_model = default_model
        self.fast_model = fast_model

    def route(self, messages: list[dict[str, str]], mode: ModelMode = 'auto') -> RouteDecision:
        if mode == 'default' or not self.fast_model or self.fast_model == self.default_model:
            return RouteDecision(self.default_model, 'default')

        content = next(
            (message['content'] for message in reversed(messages) if message['role'] == 'user'),
            '',
        )
        if len(content) > 1200:
            return RouteDecision(self.default_model, 'long_request')
        if _CODE_PATTERN.search(content):
            return RouteDecision(self.default_model, 'code_request')
        if _COMPLEX_PATTERN.search(content):
            return RouteDecision(self.default_model, 'complex_request')
        if content.count('\n') >= 4 and len(_LIST_ITEM_PATTERN.findall(content)) >= 3:
            return RouteDecision(self.default_model, 'multi_step_request')
        return RouteDecision(self.fast_model, 'simple_request')
