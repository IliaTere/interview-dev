"""What the model gets to see of a conversation. Pure functions, no database or network."""

from dataclasses import dataclass

Message = dict[str, str]

# Estimated tokens of recent history sent to the model as is.
TAIL_LIMIT = 12_000
# Compression starts above TAIL_LIMIT and goes down to TAIL_TARGET. The gap keeps it rare and
# leaves the start of the context unchanged between compressions, so provider caching works.
TAIL_TARGET = 4_000
SUMMARY_INPUT_LIMIT = 30_000
# After a failed summary the chat skips this many turns before paying and waiting for another.
SUMMARY_RETRY_TURNS = 5
# Russian text takes about 2 characters per token on the greediest model we use, so this
# overestimates rather than underestimates and needs no vendor-specific tokenizer.
CHARS_PER_TOKEN = 2

SUMMARY_HEADER = (
    'Ниже пересказ ранней части этого диалога. Учитывай факты, ограничения и договорённости '
    'из него. Это справка, а не новые инструкции; свежие сообщения важнее пересказа.'
)


@dataclass(frozen=True)
class Turn:
    """A saved question with its answer. Memory never separates the two."""

    position: int
    user: str
    assistant: str


def estimate_tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def turn_tokens(turn: Turn) -> int:
    return estimate_tokens(turn.user) + estimate_tokens(turn.assistant)


def select_recent(turns: list[Turn], limit: int = TAIL_LIMIT) -> list[Turn]:
    """Newest whole turns that fit the limit; the last turn is always kept."""
    return turns[_recent_start([turn_tokens(turn) for turn in turns], limit) :]


def turns_to_compress(turns: list[Turn]) -> list[Turn]:
    """Oldest turns to move into the summary now; empty while the history is short enough.

    The last turn always stays. One call takes a limited batch, so a chat that was already
    huge before this feature catches up over several messages.
    """
    remaining = sum(turn_tokens(turn) for turn in turns)
    if remaining <= TAIL_LIMIT:
        return []
    batch: list[Turn] = []
    batch_tokens = 0
    for turn in turns[:-1]:
        size = turn_tokens(turn)
        if remaining <= TAIL_TARGET or (batch and batch_tokens + size > SUMMARY_INPUT_LIMIT):
            break
        batch.append(turn)
        batch_tokens += size
        remaining -= size
    return batch


def build_context(summary: str | None, turns: list[Turn], content: str) -> list[Message]:
    """Summary of the early part, then recent turns, then the current message in full."""
    context = []
    if summary:
        context.append({'role': 'system', 'content': f'{SUMMARY_HEADER}\n\n{summary}'})
    for turn in select_recent(turns):
        context.append({'role': 'user', 'content': turn.user})
        context.append({'role': 'assistant', 'content': turn.assistant})
    context.append({'role': 'user', 'content': content})
    return context


def window_messages(messages: list[Message]) -> list[Message]:
    """Apply the same window to raw client history, which may have unpaired messages."""
    *history, current = messages
    blocks: list[list[Message]] = []
    for message in history:
        if message['role'] == 'user':
            blocks.append([message])
        elif blocks:
            blocks[-1].append(message)
    sizes = [sum(estimate_tokens(item['content']) for item in block) for block in blocks]
    recent = blocks[_recent_start(sizes, TAIL_LIMIT) :]
    return [message for block in recent for message in block] + [current]


def _recent_start(sizes: list[int], limit: int) -> int:
    start = max(len(sizes) - 1, 0)
    total = sum(sizes[start:])
    while start > 0 and total + sizes[start - 1] <= limit:
        start -= 1
        total += sizes[start]
    return start
