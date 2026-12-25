"""
Glue between the chat/conversation routes, the history builder and the SQLite
conversation store. No HTTP here: it raises the store's own exceptions and
the routes translate them.

History is built here and handed to ask_question(history=...), which seeds it
into query understanding only. Nothing in this module feeds history to answer
generation or verification.
"""
import logging
import re
import sqlite3

from agent.history import MAX_MESSAGES, build_history
from agent.prompts import NO_ANSWER_MESSAGE
from database import conversation_store as store
from database.conversation_store import (
    ConversationFull, ConversationNotFound, InvalidConversationId,
    UnsupportedSchemaVersion, WalUnavailable,
)

logger = logging.getLogger(__name__)

# Everything a storage call may raise that *could* mean "the database is
# unusable right now". This is only what to catch: whether an error really is
# an availability problem is decided by is_storage_unavailable(), because
# sqlite3.Error also covers integrity and programming errors, which are bugs
# and must not be reported to clients as temporary outages.
STORAGE_ERRORS = (sqlite3.Error, OSError, WalUnavailable, UnsupportedSchemaVersion)

# sqlite3 errors that mean "our code or data is wrong", never "try again later".
_NON_TRANSIENT_SQLITE = (
    sqlite3.IntegrityError,
    sqlite3.ProgrammingError,
    sqlite3.InterfaceError,
    sqlite3.DataError,
    sqlite3.NotSupportedError,
)


def is_storage_unavailable(exc: BaseException) -> bool:
    """
    True when `exc` is an infrastructure failure (answer: HTTP 503):
      - sqlite3.OperationalError: locked/busy, disk full, I/O error, cannot
        open the file;
      - sqlite3.DatabaseError raised directly: a corrupt or non-database file;
      - OSError: permissions, missing or unreachable storage;
      - WalUnavailable and UnsupportedSchemaVersion: the database cannot be
        used as configured (existing policy).
    False for integrity, programming, interface, data and not-supported
    sqlite3 errors, and for anything else: those are defects, they propagate
    as a generic 500 and are logged with full detail on the server.
    """
    if isinstance(exc, (WalUnavailable, UnsupportedSchemaVersion, OSError)):
        return True

    if isinstance(exc, sqlite3.Error):
        return not isinstance(exc, _NON_TRANSIENT_SQLITE)

    return False


# Lone UTF-16 surrogate code points: legal in a Python str, impossible to store.
_SURROGATES = re.compile("[\ud800-\udfff]")
REPLACEMENT_CHARACTER = "\ufffd"


class EmptyAnswer(Exception):
    """The answer has no content once unstorable characters are removed."""


def canonical_id(conversation_id: str) -> str:
    """
    The canonical (lowercase, hyphenated) form of a conversation id: the one
    form that is stored, used for every lookup and returned to clients.
    Raises ConversationNotFound for anything that is not a valid UUID4, so a
    malformed id is simply "not found".
    """
    try:
        return store.normalize_conversation_id(conversation_id)
    except InvalidConversationId:
        raise ConversationNotFound("Conversation not found.") from None


def load_history(conversation_id: str) -> list[dict]:
    """
    Bounded history for an existing conversation, built by the Phase 4.2
    builder from the latest stored messages. `conversation_id` should already
    be canonical (see canonical_id) but is normalized again to be safe.

    Raises ConversationNotFound for an unknown or malformed id, and
    ConversationFull if the conversation can accept no more turns, so the
    caller can refuse before paying for a model call. (The authoritative
    check is the atomic one inside save_turn.)
    """
    conversation_id = canonical_id(conversation_id)

    if not store.conversation_exists(conversation_id):
        raise ConversationNotFound("Conversation not found.")

    if store.count_turns(conversation_id) >= store.MAX_TURNS_PER_CONVERSATION:
        raise ConversationFull("Conversation is full.")

    messages = store.get_recent_messages(conversation_id, MAX_MESSAGES)

    return build_history(messages)


def _repair_text(value: str) -> str:
    """Lone surrogates (unstorable, unencodable) become U+FFFD; nothing else
    changes. NUL is kept here: citations are JSON, which stores it safely."""
    return _SURROGATES.sub(REPLACEMENT_CHARACTER, value)


def storable_context(context) -> list[dict]:
    """
    The citations exactly as they will be both saved and returned, so the
    client sees what was persisted. Text extracted from PDFs can hold lone
    surrogates, which cannot be stored or serialized; they become U+FFFD.
    Valid citations are otherwise untouched and none is dropped. Malformed
    entries (not a mapping) are skipped with a warning; missing or non-text
    fields are filled in rather than failing a request that already paid for
    generation.
    """
    cleaned = []

    for item in context or []:
        if not isinstance(item, dict):
            logger.warning("Dropping a malformed citation of type %s",
                           type(item).__name__)
            continue

        source, text = item.get("source"), item.get("text")
        source = "unknown" if source is None else str(source)
        text = "" if text is None else str(text)

        cleaned.append({"source": _repair_text(source), "text": _repair_text(text)})

    return cleaned


def storable_answer(answer: str) -> str:
    """
    The answer exactly as it will be both saved and returned. Text that cannot
    be stored is repaired *before* responding, so the client always receives
    what was persisted, never a different version:
      - NUL characters are removed;
      - lone surrogate code points become U+FFFD (the replacement character).
    Every other character, including emoji and CJK text, is left unchanged.
    """
    cleaned = answer.replace("\x00", "")
    cleaned = _SURROGATES.sub(REPLACEMENT_CHARACTER, cleaned)

    if not cleaned.strip():
        raise EmptyAnswer()

    return cleaned


def answer_kind(answer: str, context: list[dict]) -> str:
    """'no_answer' for the pipeline's fixed no-answer message (it never cites)."""
    if answer == NO_ANSWER_MESSAGE and not context:
        return "no_answer"

    return "answer"


def save_turn(conversation_id: str | None, question: str, answer: str,
              context: list[dict]) -> str:
    """
    Persist one finished turn atomically and return the conversation id. With
    no id, a new conversation is created together with the turn (nothing exists
    before this call). Raises ConversationNotFound if the conversation vanished.
    """
    kind = answer_kind(answer, context)

    if conversation_id is None:
        return store.start_conversation(question, answer, kind, context)

    conversation_id = canonical_id(conversation_id)
    store.append_turn(conversation_id, question, answer, kind, context)

    return conversation_id


def _public_sources(message: dict):
    """
    One convention for the API: an assistant message always has a list of
    citations (empty for a no-answer reply, or if none were recorded); a user
    message never has any (null).
    """
    if message["role"] != "assistant":
        return None

    return message["sources"] or []


def get_conversation(conversation_id: str) -> dict:
    """The public view of a conversation. Raises ConversationNotFound."""
    conversation = store.get_conversation(canonical_id(conversation_id))

    if conversation is None:
        raise ConversationNotFound("Conversation not found.")

    # Only fields a client needs: no row ids or other storage details.
    return {
        "id": conversation["id"],
        "created_at": conversation["created_at"],
        "updated_at": conversation["updated_at"],
        "messages": [
            {
                "role": message["role"],
                "content": message["content"],
                "kind": message["kind"],
                "sources": _public_sources(message),
                "created_at": message["created_at"],
            }
            for message in conversation["messages"]
        ],
    }


def delete_conversation(conversation_id: str) -> str:
    """Delete a conversation and its messages and return its canonical id.
    Raises ConversationNotFound."""
    conversation_id = canonical_id(conversation_id)

    if not store.delete_conversation(conversation_id):
        raise ConversationNotFound("Conversation not found.")

    return conversation_id
