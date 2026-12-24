"""Route-level error handling for POST /chat/."""
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.genai import errors

from rag.llm_service import LLMResponseError
from routes import chat as chat_route

SECRET = "AIza-SECRET-KEY-123 /internal/path traceback"


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(chat_route.router)
    return TestClient(app, raise_server_exceptions=False)


def api_error(cls, code):
    return cls(code, {"error": {"message": SECRET, "status": "S"}})


def post(client, **patch):
    with mock.patch.object(chat_route, "ask_question", **patch):
        return client.post("/chat/", json={"question": "q"})


def test_success_contract_is_unchanged(client):
    result = {"question": "q", "answer": "a",
              "context": [{"source": "s.pdf", "text": "t"}]}
    res = post(client, return_value=result)
    assert res.status_code == 200
    body = res.json()
    # Phase 4.3 adds conversation_id; every existing field is unchanged.
    assert body.pop("conversation_id")
    assert body == result


@pytest.mark.parametrize("exc", [
    api_error(errors.ClientError, 429),
    api_error(errors.ServerError, 500),
    api_error(errors.ServerError, 503),
    LLMResponseError(SECRET),
])
def test_temporary_failures_return_503(client, exc):
    res = post(client, side_effect=exc)
    assert res.status_code == 503
    assert "temporarily unavailable" in res.json()["detail"]


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_non_retryable_api_errors_return_502(client, code):
    res = post(client, side_effect=api_error(errors.ClientError, code))
    assert res.status_code == 502


@pytest.mark.parametrize("exc", [
    api_error(errors.ServerError, 503),
    api_error(errors.ClientError, 401),
    LLMResponseError(SECRET),
])
def test_error_responses_leak_no_internal_details(client, exc):
    res = post(client, side_effect=exc)
    body = res.text
    for leaked in ("AIza", "SECRET", "/internal", "traceback", "Traceback"):
        assert leaked not in body
    assert set(res.json()) == {"detail"}


def test_unrelated_errors_are_not_masked_as_503(client):
    res = post(client, side_effect=KeyError("bug"))
    assert res.status_code == 500
