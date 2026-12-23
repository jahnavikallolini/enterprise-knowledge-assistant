import logging

from fastapi import APIRouter, HTTPException
from google.genai import errors

from models.schemas import ChatRequest, ChatResponse
from rag.llm_service import LLMResponseError, TRANSIENT_NETWORK_ERRORS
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

    try:
        response = ask_question(request.question)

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

    return ChatResponse(
        question=response["question"],
        answer=response["answer"],
        context=response["context"]
    )