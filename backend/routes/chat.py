import logging

from fastapi import APIRouter, HTTPException
from google.genai import errors

from database.conversation_store import ConversationNotFound
from models.schemas import ChatRequest, ChatResponse
from rag.llm_service import LLMResponseError, TRANSIENT_NETWORK_ERRORS
from routes.conversations import NOT_FOUND_DETAIL, STORAGE_UNAVAILABLE_DETAIL
from services import conversation_service as conversations
from services.rag_service import ask_question

logger = logging.getLogger(__name__)

UNAVAILABLE_DETAIL = "The AI model is temporarily unavailable. Please try again."

router = APIRouter(
    prefix="/chat",
    tags=["Chat"]
)


@router.post(
    "/",
    response_model=ChatResponse,
    summary="Ask a question about uploaded documents"
)
def chat(request: ChatRequest):

    # 1. Continuing a conversation: it must exist (404 otherwise, before any
    #    LLM call), and its bounded history is built by the Phase 4.2 builder.
    history = None

    if request.conversation_id is not None:
        try:
            history = conversations.load_history(request.conversation_id)

        except ConversationNotFound:
            raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)

        except conversations.STORAGE_ERRORS:
            logger.exception("Conversation storage error")
            raise HTTPException(
                status_code=503,
                detail=STORAGE_UNAVAILABLE_DETAIL
            )

    # 2. Generate. Nothing has been written yet, so any failure here leaves no
    #    trace in the conversation store.
    try:
        if history is None:
            response = ask_question(request.question)
        else:
            response = ask_question(request.question, history=history)

    except LLMResponseError:
        # Gemini answered, but with nothing usable. A retry may succeed.
        logger.exception("Unusable Gemini response")
        raise HTTPException(
            status_code=503,
            detail=UNAVAILABLE_DETAIL
        )

    except TRANSIENT_NETWORK_ERRORS:
        # Connection failure or timeout talking to Gemini (retries exhausted).
        logger.exception("Network error calling Gemini")
        raise HTTPException(status_code=503, detail=UNAVAILABLE_DETAIL)

    except errors.APIError as exc:
        logger.exception("Gemini API error")

        if exc.code == 429 or (exc.code or 0) >= 500:
            raise HTTPException(
                status_code=503,
                detail=UNAVAILABLE_DETAIL
            )

        # Other 4xx (bad key, bad request): not fixable by retrying.
        raise HTTPException(
            status_code=502,
            detail="The AI service could not process this request."
        )

    # 3. Persist the finished turn atomically, then respond with exactly what
    #    was stored. NUL characters (unstorable) are removed first, so the
    #    client never sees a different answer than the one saved.
    try:
        answer = conversations.storable_answer(response["answer"])

    except conversations.EmptyAnswer:
        logger.error("Generated answer was empty after sanitizing")
        raise HTTPException(status_code=503, detail=UNAVAILABLE_DETAIL)

    try:
        conversation_id = conversations.save_turn(
            request.conversation_id,
            request.question,
            answer,
            response["context"]
        )

    except ConversationNotFound:
        # Deleted while the answer was being generated. The turn is not saved
        # and no new conversation is silently created in its place.
        raise HTTPException(status_code=404, detail=NOT_FOUND_DETAIL)

    except conversations.STORAGE_ERRORS:
        logger.exception("Conversation storage error")
        raise HTTPException(status_code=503, detail=STORAGE_UNAVAILABLE_DETAIL)

    return ChatResponse(
        question=response["question"],
        answer=answer,
        context=response["context"],
        conversation_id=conversation_id
    )
