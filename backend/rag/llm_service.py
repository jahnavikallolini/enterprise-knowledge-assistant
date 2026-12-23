import os
import time
import logging

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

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


def _is_retryable(exc: Exception) -> bool:
    """Retry on rate limits (429) and transient server errors (5xx)."""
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


def generate_text(prompt: str, system: str | None = None) -> str:
    config = (
        types.GenerateContentConfig(system_instruction=system)
        if system else None
    )

    return _generate_with_retry(prompt, config).text


def generate_json(prompt: str, schema):
    """
    Generate structured output validated against a Pydantic model class.
    """

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=schema
    )

    response = _generate_with_retry(prompt, config)

    if isinstance(response.parsed, schema):
        return response.parsed

    return schema.model_validate_json(response.text)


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

    return _generate_with_retry(prompt).text