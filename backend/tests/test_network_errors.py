"""Transport failures: retried inside llm_service, reported as 503 by the route."""
import types
from unittest import mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent import graph as graph_mod
from agent.schemas import AnswerVerification
from rag import llm_service as llm
from routes import chat as chat_route
from test_integration import FakeGemini

SECRET = "https://generativelanguage.googleapis.com/v1?key=AIza-SECRET"
REQUEST = httpx.Request("POST", SECRET)

TRANSIENT = [
    httpx.ConnectError(SECRET, request=REQUEST),
    httpx.ConnectTimeout(SECRET, request=REQUEST),
    httpx.ReadTimeout(SECRET, request=REQUEST),
    httpx.PoolTimeout(SECRET, request=REQUEST),
    httpx.ReadError(SECRET, request=REQUEST),
    httpx.RemoteProtocolError(SECRET, request=REQUEST),
]
NOT_TRANSIENT = [
    httpx.UnsupportedProtocol(SECRET, request=REQUEST),
    httpx.ProxyError(SECRET, request=REQUEST),
    KeyError("bug"),
    ValueError("bug"),
    TypeError("bug"),
]
ids = lambda e: type(e).__name__


@pytest.fixture()
def sleeps(monkeypatch):
    recorded = []
    monkeypatch.setattr(llm.time, "sleep", recorded.append)
    return recorded


def ok(text="fine"):
    return types.SimpleNamespace(text=text, parsed=None)


# --- llm_service retry behaviour ---------------------------------------------
@pytest.mark.parametrize("exc", TRANSIENT, ids=ids)
def test_transient_network_error_is_retried_then_succeeds(sleeps, exc):
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=[exc, exc, ok()]) as call:
        assert llm.generate_text("p") == "fine"
    assert call.call_count == 3
    assert sleeps == [1.0, 2.0]                    # exponential backoff


@pytest.mark.parametrize("exc", TRANSIENT[:3], ids=ids)
def test_exhausted_network_retries_reraise_original(sleeps, exc):
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=exc) as call:
        with pytest.raises(type(exc)):
            llm.generate_text("p")
    assert call.call_count == llm.MAX_RETRIES + 1
    assert sleeps == [1.0, 2.0, 4.0]


@pytest.mark.parametrize("exc", NOT_TRANSIENT, ids=ids)
def test_non_transient_errors_are_not_retried(sleeps, exc):
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=exc) as call:
        with pytest.raises(type(exc)):
            llm.generate_text("p")
    assert call.call_count == 1
    assert sleeps == []


def test_generate_json_and_answer_share_the_network_retry(sleeps):
    exc = httpx.ConnectError("x", request=REQUEST)
    good = ok('{"grounded": true, "reason": "r"}')
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=[exc, good]):
        assert llm.generate_json("p", AnswerVerification).grounded is True
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=[exc, ok("answer")]):
        assert llm.generate_answer("q", [{"text": "c"}]) == "answer"


# --- route mapping -------------------------------------------------------------
@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(chat_route.router)
    return TestClient(app, raise_server_exceptions=False)


def post(client, **patch):
    with mock.patch.object(chat_route, "ask_question", **patch):
        return client.post("/chat/", json={"question": "q"})


@pytest.mark.parametrize("exc", TRANSIENT, ids=ids)
def test_route_maps_network_errors_to_safe_503(client, exc):
    res = post(client, side_effect=exc)
    assert res.status_code == 503
    assert res.json() == {"detail": chat_route.UNAVAILABLE_DETAIL}
    for leaked in ("AIza", "SECRET", "googleapis", "Traceback", "httpx"):
        assert leaked not in res.text


@pytest.mark.parametrize("exc", NOT_TRANSIENT, ids=ids)
def test_route_does_not_turn_programming_errors_into_503(client, exc):
    res = post(client, side_effect=exc)
    assert res.status_code == 500
    for leaked in ("AIza", "SECRET", "bug"):
        assert leaked not in res.text


def test_route_503_message_matches_other_temporary_failures(client):
    from google.genai import errors
    api = errors.ServerError(503, {"error": {"message": "m", "status": "S"}})
    assert post(client, side_effect=api).json() == post(
        client, side_effect=TRANSIENT[0]).json()


# --- end to end: real route + real graph + real retry layer ---------------------
@pytest.fixture()
def fresh_graph(monkeypatch):
    monkeypatch.setattr(graph_mod, "_graph", None)


def test_connection_failure_end_to_end_returns_503(client, sleeps, fresh_graph):
    exc = httpx.ConnectError(SECRET, request=REQUEST)
    with mock.patch.object(llm.client.models, "generate_content",
                           side_effect=exc) as call:
        res = client.post("/chat/", json={"question": "q"})
    assert res.status_code == 503
    assert res.json() == {"detail": chat_route.UNAVAILABLE_DETAIL}
    assert call.call_count == llm.MAX_RETRIES + 1
    assert "SECRET" not in res.text


def test_verifier_network_outage_never_returns_the_answer(
        client, sleeps, fresh_graph):
    from agent import nodes

    class VerifierDown(FakeGemini):
        def __call__(self, model, contents, config=None):
            if getattr(config, "response_schema", None) is AnswerVerification:
                raise httpx.ReadTimeout(SECRET, request=REQUEST)
            return super().__call__(model, contents, config)

    docs = [{"text": "Employees receive 20 days of annual leave.",
             "source": "hr.pdf", "distance": 0.1}]
    with mock.patch.object(nodes, "retrieve_context", return_value=docs), \
         mock.patch.object(llm.client.models, "generate_content", VerifierDown()):
        res = client.post("/chat/", json={"question": "leave?"})
    assert res.status_code == 503
    assert "answer" not in res.json()
    assert "20 days" not in res.text
