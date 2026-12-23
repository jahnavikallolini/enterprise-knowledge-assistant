import os
import time
import logging

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

load_dotenv()

client = genai.Client(
    api_key=os.getenv(
        "GEMINI_API_KEY"
    )
)


logger = logging.getLogger(__name__)

MODEL_NAME = "gemini-2.5-flash"
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0


# The SDK does not wrap httpx errors, so connection failures and timeouts reach
# callers as these classes. Only transient network conditions are listed:
# UnsupportedProtocol, ProxyError and LocalProtocolError indicate a bad
# configuration or a client bug and must not be retried or reported as 503.
TRANSIENT_NETWORK_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
)


class LLMResponseError(RuntimeError):
    """Gemini returned no usable content, or content that failed validation."""


def _is_retryable(exc: Exception) -> bool:
    """Retry on 429, 5xx and transient network failures (connect/timeout)."""
    if isinstance(exc, TRANSIENT_NETWORK_ERRORS):
        return True

    return isinstance(exc, errors.APIError) and (
        exc.code == 429 or (exc.code or 0) >= 500
    )


def _generate_with_retry(contents, config=None):
    for attempt in range(MAX_RETRIES + 1):
        try:
            return client.models.generate_content(
                model=MODEL_NAME,
                contents=contents,
                config=config
            )
        except Exception as exc:
            if attempt == MAX_RETRIES or not _is_retryable(exc):
                raise
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            logger.warning(
                "Gemini call failed (%s); retrying in %.1fs",
                exc, delay
            )
            time.sleep(delay)


def _require_text(response) -> str:
    """Return response.text, raising instead of returning None or blank."""
    text = response.text

    if not text or not text.strip():
        raise LLMResponseError(
            "Gemini returned an empty response "
            "(it may have been blocked or truncated)."
        )

    return text


def generate_text(prompt: str, system: str | None = None) -> str:
    config = (
        types.GenerateContentConfig(system_instruction=system)
        if system else None
    )

    return _require_text(_generate_with_retry(prompt, config))


def generate_json(prompt: str, schema):
    """
    Generate structured output validated against a Pydantic model class.

    Raises TypeError if schema is not a BaseModel subclass, and
    LLMResponseError if the response is empty or does not match the schema.
    """

    if not (isinstance(schema, type) and issubclass(schema, BaseModel)):
        raise TypeError("schema must be a Pydantic BaseModel subclass.")

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=schema
    )

    response = _generate_with_retry(prompt, config)

    if isinstance(response.parsed, schema):
        return response.parsed

    try:
        return schema.model_validate_json(_require_text(response))
    except ValidationError as exc:
        raise LLMResponseError(
            f"Gemini returned structured output that does not match "
            f"{schema.__name__}: {exc}"
        ) from exc


def generate_answer(
    question: str,
    context_chunks: list[dict]
):

    context = "\n\n".join(
        chunk["text"]
        for chunk in context_chunks
    )

    prompt = f"""
You are an enterprise knowledge assistant.

Answer the user's question using ONLY the provided context.

If the answer is not present in the context, clearly say that the information could not be found in the uploaded documents.

Write your answer in clear, well-formatted Markdown.

Context:
{context}

Question:
{question}

Answer:
"""

    return _require_text(_generate_with_retry(prompt))