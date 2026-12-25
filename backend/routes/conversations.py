import logging
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException

from database.conversation_store import ConversationFull, ConversationNotFound
from models.schemas import ConversationResponse, DeleteConversationResponse
from services import conversation_service as conversations

logger = logging.getLogger(__name__)

NOT_FOUND_DETAIL = "Conversation not found."
STORAGE_UNAVAILABLE_DETAIL = (
    "Conversation storage is temporarily unavailable. Please try again."
)

CONVERSATION_FULL_DETAIL = (
    "This conversation has reached its maximum length. "
    "Please start a new conversation."
)


@contextmanager
def storage_guard():
    """
    Turn infrastructure failures from the conversation store into a 503 with a
    fixed message (never the exception text, which can hold file paths). Any
    other error, including sqlite3 integrity and programming errors, is a
    defect: it is logged here with full detail and re-raised unchanged, so the
    client receives a generic 500 rather than a misleading "try again later".
    """
    try:
        yield

    except conversations.STORAGE_ERRORS as exc:
        if not conversations.is_storage_unavailable(exc):
            logger.exception("Unexpected conversation storage error")
            raise

        logger.exception("Conversation storage unavailable")
        raise HTTPException(
            status_code=503,
            detail=STORAGE_UNAVAILABLE_DETAIL
        ) from None


router = APIRouter(
    prefix="/conversations",
    tags=["Conversations"]
)


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
    summary="Get a conversation and its messages"
)
def get_conversation(conversation_id: str):
    try:
        with storage_guard():
            return conversations.get_conversation(conversation_id)

    except ConversationNotFound:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)


@router.delete(
    "/{conversation_id}",
    response_model=DeleteConversationResponse,
    summary="Delete a conversation and its messages"
)
def delete_conversation(conversation_id: str):
    try:
        with storage_guard():
            canonical = conversations.delete_conversation(conversation_id)

    except ConversationNotFound:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)

    return DeleteConversationResponse(
        status="deleted",
        conversation_id=canonical
    )
