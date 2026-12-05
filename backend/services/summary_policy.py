import re

MAX_SUMMARY_CHARS = 1600
REFUSAL_MARKERS = (
    "i'm sorry",
    'i cannot assist',
    'i can’t assist',
    'cannot help',
    'не могу помочь',
    'не могу выполнить',
    'cannot comply',
)


def acceptable_summary(text: str) -> bool:
    value = text.strip()
    if not value or '\0' in value or len(value) > MAX_SUMMARY_CHARS:
        return False
    normalized = value.casefold()
    return not any(re.search(re.escape(marker), normalized) for marker in REFUSAL_MARKERS)
