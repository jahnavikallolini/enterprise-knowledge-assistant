from typing import List, Optional

from pydantic import BaseModel, ValidationError, field_validator
from pydantic_core import InitErrorDetails


# Longest accepted question, in Unicode characters (code points, not bytes).
# Far beyond any real question, yet small enough that a request cannot make the
# query-understanding prompt, the embedding call or the stored turn unbounded.
MAX_QUESTION_CHARS = 10_000


class ChatRequest(BaseModel):
    question: str
    # Omit to start a new conversation; send the id from a previous response to
    # continue one. Existing clients that send only "question" are unaffected.
    conversation_id: Optional[str] = None

    @field_validator("question")
    @classmethod
    def question_must_be_storable(cls, value: str) -> str:
        # The question is saved verbatim with the answer. The conversation store
        # rejects blank text and NUL characters, so reject them up front (422)
        # rather than after paying for an LLM call.
        if not value.strip():
            raise ValueError("question must not be blank")

        if len(value) > MAX_QUESTION_CHARS:
            raise ValueError(
                f"question must be at most {MAX_QUESTION_CHARS} characters long"
            )

        if "\x00" in value:
            raise ValueError("question must not contain NUL characters")

        # A lone surrogate (valid in JSON as "\\ud800", not in UTF-8) cannot be
        # stored, so reject it here, before any model call or database work.
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            # A plain ValueError would make FastAPI echo the offending text
            # back in the 422 body ("input"), and that text cannot be encoded
            # either, which would turn the 422 into a 500. Report a fixed
            # placeholder as the input instead.
            raise ValidationError.from_exception_data(
                "ChatRequest",
                [InitErrorDetails(
                    type="value_error",
                    loc=(),
                    input="<invalid Unicode>",
                    ctx={"error": ValueError("question must be valid Unicode text")}
                )]
            ) from None

        return value


class Source(BaseModel):
    source: str
    text: str


class ChatResponse(BaseModel):
    question: str
    answer: str
    context: List[Source]
    conversation_id: str


class MessageResponse(BaseModel):
    role: str                       # "user" or "assistant"
    content: str
    kind: Optional[str] = None      # assistant only: "answer" or "no_answer"
    sources: Optional[List[Source]] = None   # assistant only: citations
    created_at: str                 # ISO-8601 UTC


class ConversationResponse(BaseModel):
    id: str
    created_at: str
    updated_at: str
    messages: List[MessageResponse]   # chronological, oldest first


class DeleteConversationResponse(BaseModel):
    status: str
    conversation_id: str


class UploadResponse(BaseModel):
    status: str
    message: str
    total_chunks: int


class DocumentResponse(BaseModel):
    filename: str


class HealthResponse(BaseModel):
    status: str