import logging

from fastapi import APIRouter, HTTPException

from database.conversation_store import ConversationNotFound
from models.schemas import ConversationResponse, DeleteConversationResponse
from services import conversation_service as conversations

logger = logging.getLogger(__name__)

NOT_FOUND_DETAIL = "Conversation not found."
STORAGE_UNAVAILABLE_DETAIL = (
    "Conversation storage is temporarily unavailable. Please try again."
)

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
        return conversations.get_conversation(conversation_id)

    except ConversationNotFound:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)

    except conversations.STORAGE_ERRORS:
        logger.exception("Conversation storage error")
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE_DETAIL)


@router.delete(
    "/{conversation_id}",
    response_model=DeleteConversationResponse,
    summary="Delete a conversation and its messages"
)
def delete_conversation(conversation_id: str):
    try:
        conversations.delete_conversation(conversation_id)

    except ConversationNotFound:
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)

    except conversations.STORAGE_ERRORS:
        logger.exception("Conversation storage error")
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE_DETAIL)

    return DeleteConversationResponse(
        status="deleted",
        conversation_id=conversation_id
    )
