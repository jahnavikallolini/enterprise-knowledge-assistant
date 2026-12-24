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
    ConversationNotFound, InvalidConversationId, UnsupportedSchemaVersion,
    WalUnavailable,
)

logger = logging.getLogger(__name__)

# Anything that means "the conversation database is unusable right now".
STORAGE_ERRORS = (sqlite3.Error, OSError, WalUnavailable, UnsupportedSchemaVersion)


# Lone UTF-16 surrogate code points: legal in a Python str, impossible to store.
_SURROGATES = re.compile("[\ud800-\udfff]")
REPLACEMENT_CHARACTER = "\ufffd"


class EmptyAnswer(Exception):
    """The answer has no content once unstorable characters are removed."""


def load_history(conversation_id: str) -> list[dict]:
    """
    Bounded history for an existing conversation, built by the Phase 4.2
    builder from the latest stored messages.

    Raises ConversationNotFound for an unknown id and for a malformed one: an
    id that cannot name a conversation is simply not found.
    """
    try:
        if not store.conversation_exists(conversation_id):
            raise ConversationNotFound("Conversation not found.")

        messages = store.get_recent_messages(conversation_id, MAX_MESSAGES)

    except InvalidConversationId:
        raise ConversationNotFound("Conversation not found.") from None

    return build_history(messages)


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

    try:
        store.append_turn(conversation_id, question, answer, kind, context)
    except InvalidConversationId:
        raise ConversationNotFound("Conversation not found.") from None

    return conversation_id


def get_conversation(conversation_id: str) -> dict:
    """The public view of a conversation. Raises ConversationNotFound."""
    try:
        conversation = store.get_conversation(conversation_id)
    except InvalidConversationId:
        conversation = None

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
                "sources": message["sources"],
                "created_at": message["created_at"],
            }
            for message in conversation["messages"]
        ],
    }


def delete_conversation(conversation_id: str) -> None:
    """Delete a conversation and its messages. Raises ConversationNotFound."""
    try:
        deleted = store.delete_conversation(conversation_id)
    except InvalidConversationId:
        deleted = False

    if not deleted:
        raise ConversationNotFound("Conversation not found.")
