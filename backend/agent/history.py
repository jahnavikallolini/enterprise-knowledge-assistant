"""
Builds the bounded conversation history given to query understanding.

Input: messages as returned by database.conversation_store (chronological
dicts with role, content, kind and sources). Output: [{role, content}] for
AgentState.history. History only helps interpret the next question; it is never
evidence, so it carries no citation excerpts and is kept small.

History is made of COMPLETE turns: a user message immediately followed by its
assistant reply. Trimming removes whole turns, oldest first, so the result never
starts with (or contains) an orphaned assistant message. A message without its
counterpart is dropped, never invented.

Pure functions: no I/O, no LLM, and the input messages are never mutated.
"""
import json
import re

from .serialization import history_document

# --- every limit lives here --------------------------------------------------
MAX_MESSAGES = 6               # latest messages considered (= 3 turns)
MAX_USER_CHARS = 400           # per user message
MAX_ASSISTANT_CHARS = 600      # per assistant message (before the sources tag)
MAX_TOTAL_CHARS = 3000         # budget for the history document as sent in the prompt
MAX_SOURCE_FILES = 5           # filenames listed per assistant message
MAX_FILENAME_CHARS = 80
MIN_SHRUNK_CHARS = 20          # a lone oversized turn is shortened down to this
TRUNCATION_MARK = "..."
NO_ANSWER_MARKER = "(no answer found)"

MAX_TURNS = MAX_MESSAGES // 2

_ROLES = ("user", "assistant")
_WHITESPACE = re.compile(r"\s+")


def serialized_size(turns: list[dict]) -> int:
    """
    Length of the history exactly as the prompt embeds it: the shared JSON
    document (ASCII-escaped and indented), not the raw character count.
    """
    return len(history_document(turns))


def _squash(text: str) -> str:
    """Collapse all whitespace (newlines, tabs, odd separators) to one space."""
    return _WHITESPACE.sub(" ", text).strip()


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text

    return text[:max(limit - len(TRUNCATION_MARK), 0)].rstrip() + TRUNCATION_MARK


def _source_files(message: dict) -> list[str]:
    """Distinct citation filenames in order; anything malformed is ignored."""
    sources = message.get("sources")

    if sources is None and isinstance(message.get("sources_json"), str):
        try:
            sources = json.loads(message["sources_json"])
        except ValueError:
            return []

    if not isinstance(sources, list):
        return []

    files = []

    for item in sources:
        name = item.get("source") if isinstance(item, dict) else None

        if not isinstance(name, str):
            continue

        name = _truncate(_squash(name), MAX_FILENAME_CHARS)

        if name and name not in files:
            files.append(name)

    return files[:MAX_SOURCE_FILES]


def _usable(message) -> bool:
    """A message that can become a history turn."""
    if not isinstance(message, dict):
        return False

    role, content = message.get("role"), message.get("content")

    if role not in _ROLES or not isinstance(content, str):
        return False

    if role == "assistant" and message.get("kind") == "no_answer":
        return True

    return bool(_squash(content))


def _complete_turns(messages) -> list[tuple[dict, dict]]:
    """
    Pair a usable user message with the message IMMEDIATELY after it, and only
    if that is a usable assistant message. Adjacency is strict, in the original
    stored sequence: unusable messages are never skipped over, so a question is
    never paired with a reply that may belong to something else. Anything that
    does not form a complete adjacent turn is discarded:
      - a user message followed by a blank, malformed, system or other
        unusable message, by another user message, or by nothing;
      - an assistant message not directly preceded by a usable user message.
    Processing continues after a discarded message, so later valid turns are
    kept.
    """
    pairs = []
    pending_user = None

    for message in messages:
        usable = _usable(message)

        if usable and message["role"] == "user":
            pending_user = message      # replaces (discards) an unanswered one
        elif usable and pending_user is not None:
            pairs.append((pending_user, message))
            pending_user = None
        else:
            pending_user = None         # unusable or orphaned: break adjacency

    return pairs


def _render(pair, scale: float = 1.0, with_sources: bool = True) -> list[dict]:
    """The two history turns for one complete turn, at a given size scale."""
    user_message, assistant_message = pair

    user_text = _squash(user_message["content"])
    user_cap = max(int(MAX_USER_CHARS * scale), MIN_SHRUNK_CHARS)
    turns = [{"role": "user", "content": _truncate(user_text, user_cap)}]

    if assistant_message.get("kind") == "no_answer":
        content = NO_ANSWER_MARKER
    else:
        cap = max(int(MAX_ASSISTANT_CHARS * scale), MIN_SHRUNK_CHARS)
        content = _truncate(_squash(assistant_message["content"]), cap)
        files = _source_files(assistant_message) if with_sources else []

        if files:
            content += f" [sources: {', '.join(files)}]"

    turns.append({"role": "assistant", "content": content})
    return turns


def _shrink_to_fit(pair) -> list[dict]:
    """
    The newest turn alone is over budget (long or escape-heavy text). Keep it
    whole but shorter: drop the sources tag, then halve the caps. Returns []
    only if even the smallest form does not fit.
    """
    scale = 1.0

    while True:
        turns = _render(pair, scale, with_sources=False)

        if serialized_size(turns) <= MAX_TOTAL_CHARS:
            return turns

        if (MAX_USER_CHARS * scale <= MIN_SHRUNK_CHARS
                and MAX_ASSISTANT_CHARS * scale <= MIN_SHRUNK_CHARS):
            return []

        scale /= 2


def build_history(messages) -> list[dict]:
    """The bounded [{role, content}] history for these stored messages."""
    if not messages:
        return []

    try:
        messages = list(messages)
    except TypeError:
        return []

    pairs = _complete_turns(messages)[-MAX_TURNS:]
    rendered = [_render(pair) for pair in pairs]

    # Over budget: drop whole turns, oldest first.
    while rendered and serialized_size(
            [turn for pair in rendered for turn in pair]) > MAX_TOTAL_CHARS:
        if len(rendered) == 1:
            return _shrink_to_fit(pairs[-1])

        rendered.pop(0)
        pairs.pop(0)

    return [turn for pair in rendered for turn in pair]
