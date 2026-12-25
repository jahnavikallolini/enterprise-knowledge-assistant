"""Phase 4.3 tests: persistent conversations behind POST /chat/ and the
/conversations endpoints. Every test uses its own temporary SQLite database."""
import json
import re
import sqlite3
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.genai import errors

from agent import history as H, prompts
from agent.schemas import (
    AnswerVerification, ChunkGrade, GradingResult, QueryAnalysis,
)
from conftest import FakeRetriever, chunk
from database import conversation_store as cs
from rag.llm_service import LLMResponseError
from routes import chat as chat_route, conversations as conv_route
from services import conversation_service as service

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
UNKNOWN = "11111111-1111-4111-8111-111111111111"
CTX = [{"source": "hr.pdf", "text": "Ten days of leave."}]


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    path = tmp_path / "conversations.sqlite3"
    monkeypatch.setenv("CONVERSATION_DB_PATH", str(path))
    return path


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(chat_route.router)
    app.include_router(conv_route.router)
    return TestClient(app, raise_server_exceptions=False)


def result(question="q", answer="A", context=CTX):
    return {"question": question, "answer": answer, "context": context}


def post(client, body, **patch):
    with mock.patch.object(chat_route, "ask_question", **patch) as ask:
        res = client.post("/chat/", json=body)
    return res, ask


def db_rows(temp_db, table):
    if not temp_db.exists():
        return []
    with sqlite3.connect(temp_db) as conn:
        return conn.execute(f"SELECT * FROM {table}").fetchall()


# --- new conversations ---------------------------------------------------------
def test_first_request_creates_and_returns_a_conversation(client):
    res, ask = post(client, {"question": "What is leave?"},
                    return_value=result("What is leave?", "Ten days."))
    assert res.status_code == 200
    body = res.json()
    assert UUID4.match(body["conversation_id"])
    assert {"question", "answer", "context", "conversation_id"} == set(body)
    assert (body["question"], body["answer"], body["context"]) == (
        "What is leave?", "Ten days.", CTX)
    ask.assert_called_once_with("What is leave?")        # no history for a new one


def test_first_turn_is_persisted(client):
    res, _ = post(client, {"question": "What is leave?"},
                  return_value=result("What is leave?", "Ten days."))
    stored = cs.get_conversation(res.json()["conversation_id"])
    assert [(m["role"], m["content"], m["kind"]) for m in stored["messages"]] == [
        ("user", "What is leave?", None), ("assistant", "Ten days.", "answer")]
    assert stored["messages"][1]["sources"] == CTX


def test_no_answer_is_persisted_with_its_kind_and_no_sources(client):
    res, _ = post(client, {"question": "q"},
                  return_value=result(answer=prompts.NO_ANSWER_MESSAGE, context=[]))
    msgs = cs.get_conversation(res.json()["conversation_id"])["messages"]
    assert msgs[1]["kind"] == "no_answer"
    assert msgs[1]["content"] == prompts.NO_ANSWER_MESSAGE
    assert not msgs[1]["sources"]
    assert res.json()["answer"] == prompts.NO_ANSWER_MESSAGE


def test_answer_with_citations_is_never_classified_as_no_answer(client):
    res, _ = post(client, {"question": "q"},
                  return_value=result(answer=prompts.NO_ANSWER_MESSAGE, context=CTX))
    assert cs.get_conversation(res.json()["conversation_id"])["messages"][1]["kind"] == "answer"


@pytest.mark.parametrize("failure", [
    LLMResponseError("x"),
    errors.ServerError(503, {"error": {"message": "m", "status": "S"}}),
    errors.ClientError(401, {"error": {"message": "m", "status": "S"}}),
])
def test_failed_generation_creates_no_conversation(client, temp_db, failure):
    res, _ = post(client, {"question": "q"}, side_effect=failure)
    assert res.status_code in (502, 503)
    assert db_rows(temp_db, "conversations") == []
    assert db_rows(temp_db, "messages") == []


def test_persistence_failure_leaves_no_partial_conversation(client, temp_db):
    cs.init_db()
    real = cs._insert_message

    def fail_on_assistant(conn, cid, role, *args):
        if role == "assistant":
            raise sqlite3.OperationalError("disk full at /secret/path")
        return real(conn, cid, role, *args)

    with mock.patch.object(cs, "_insert_message", fail_on_assistant):
        res, _ = post(client, {"question": "q"}, return_value=result())
    assert res.status_code == 503
    assert "secret" not in res.text and "disk" not in res.text
    assert "conversation_id" not in res.json()
    assert db_rows(temp_db, "conversations") == []
    assert db_rows(temp_db, "messages") == []


def test_storage_unavailable_maps_to_503_without_leaks(client):
    with mock.patch.object(service.store, "start_conversation",
                           side_effect=cs.WalUnavailable("C:/secret/db.sqlite3")):
        res, _ = post(client, {"question": "q"}, return_value=result())
    assert res.status_code == 503
    assert "secret" not in res.text and "WAL" not in res.text


def test_no_conversation_is_created_before_generation_succeeds(client, temp_db):
    seen = {}

    def ask(question, **kw):
        seen["rows"] = db_rows(temp_db, "conversations")
        return result()

    res, _ = post(client, {"question": "q"}, side_effect=ask)
    assert res.status_code == 200 and seen["rows"] == []
    assert len(db_rows(temp_db, "conversations")) == 1


# --- existing conversations -----------------------------------------------------
def started(question="What is the leave policy?", answer="Ten days.", context=CTX):
    return cs.start_conversation(question, answer, "answer", context)


def test_history_is_built_by_the_phase_4_2_builder_and_passed_to_ask_question(client):
    cid = started()
    cs.append_turn(cid, "And sick leave?", "Five days.", "answer", CTX)
    expected = H.build_history(cs.get_recent_messages(cid, 100))

    res, ask = post(client, {"question": "and carry over?", "conversation_id": cid},
                    return_value=result("and carry over?", "No."))
    assert res.status_code == 200
    ask.assert_called_once_with("and carry over?", history=expected)
    assert [t["content"] for t in expected][:2] == [
        "What is the leave policy?", "Ten days. [sources: hr.pdf]"]


def test_history_passed_is_bounded_by_the_builder(client):
    cid = started("q0", "a0")
    for i in range(1, 10):
        cs.append_turn(cid, f"q{i}" * 150, f"a{i}" * 250, "answer", CTX)
    res, ask = post(client, {"question": "next", "conversation_id": cid},
                    return_value=result())
    history = ask.call_args.kwargs["history"]
    assert len(history) <= H.MAX_MESSAGES
    assert H.serialized_size(history) <= H.MAX_TOTAL_CHARS
    assert history[0]["role"] == "user"
    assert "q0" not in json.dumps(history)           # old turns are not sent


def test_new_turn_is_appended_and_same_id_returned(client):
    cid = started()
    res, _ = post(client, {"question": "and sick leave?", "conversation_id": cid},
                  return_value=result("and sick leave?", "Five days."))
    assert res.json()["conversation_id"] == cid
    msgs = cs.get_conversation(cid)["messages"]
    assert [m["content"] for m in msgs] == [
        "What is the leave policy?", "Ten days.", "and sick leave?", "Five days."]
    assert len(db_rows(cs.get_db_path(), "conversations")) == 1


def test_this_turn_is_not_in_its_own_history(client):
    cid = started()
    res, ask = post(client, {"question": "brand new question", "conversation_id": cid},
                    return_value=result())
    assert "brand new question" not in json.dumps(ask.call_args.kwargs["history"])


@pytest.mark.parametrize("bad", [UNKNOWN, "not-a-uuid", "", "../../etc/passwd",
                                 "11111111-1111-1111-8111-111111111111",
                                 "1111111111114111811111111111111111"])
def test_unknown_and_malformed_ids_return_404_before_any_llm_call(client, bad):
    res, ask = post(client, {"question": "q", "conversation_id": bad},
                    return_value=result())
    assert res.status_code == 404
    assert res.json() == {"detail": "Conversation not found."}
    ask.assert_not_called()


def test_failed_generation_does_not_append_a_turn(client):
    cid = started()
    res, _ = post(client, {"question": "q2", "conversation_id": cid},
                  side_effect=LLMResponseError("x"))
    assert res.status_code == 503
    assert cs.count_messages(cid) == 2


def test_persistence_failure_on_append_keeps_the_conversation_intact(client):
    cid = started()
    real = cs._insert_message

    def fail_on_assistant(conn, c, role, *a):
        if role == "assistant":
            raise sqlite3.OperationalError("boom")
        return real(conn, c, role, *a)

    with mock.patch.object(cs, "_insert_message", fail_on_assistant):
        res, _ = post(client, {"question": "q2", "conversation_id": cid},
                      return_value=result())
    assert res.status_code == 503
    assert [m["content"] for m in cs.get_conversation(cid)["messages"]] == [
        "What is the leave policy?", "Ten days."]       # nothing half-written


def test_conversation_deleted_during_generation_returns_404_and_creates_nothing(client, temp_db):
    cid = started()

    def delete_then_answer(question, **kw):
        cs.delete_conversation(cid)
        return result()

    res, _ = post(client, {"question": "q2", "conversation_id": cid},
                  side_effect=delete_then_answer)
    assert res.status_code == 404
    assert db_rows(temp_db, "conversations") == []
    assert db_rows(temp_db, "messages") == []


def test_conversation_storage_error_while_loading_history_is_503(client):
    with mock.patch.object(service.store, "conversation_exists",
                           side_effect=sqlite3.OperationalError("locked /secret")):
        res, ask = post(client, {"question": "q", "conversation_id": UNKNOWN},
                        return_value=result())
    assert res.status_code == 503 and "secret" not in res.text
    ask.assert_not_called()


# --- request validation ---------------------------------------------------------
def test_requests_without_conversation_id_still_work(client):
    res, _ = post(client, {"question": "q"}, return_value=result())
    assert res.status_code == 200


def test_explicit_null_conversation_id_starts_a_new_conversation(client):
    res, _ = post(client, {"question": "q", "conversation_id": None},
                  return_value=result())
    assert res.status_code == 200 and UUID4.match(res.json()["conversation_id"])


@pytest.mark.parametrize("question", ["", "   \n\t", "has\x00nul", "\x00"])
def test_unstorable_questions_are_rejected_before_any_llm_call(client, temp_db, question):
    res, ask = post(client, {"question": question}, return_value=result())
    assert res.status_code == 422
    ask.assert_not_called()
    assert db_rows(temp_db, "conversations") == []


def test_non_string_conversation_id_is_a_validation_error(client):
    res, ask = post(client, {"question": "q", "conversation_id": 5},
                    return_value=result())
    assert res.status_code == 422
    ask.assert_not_called()


def test_nul_in_generated_answer_is_removed_before_saving_and_responding(client):
    res, _ = post(client, {"question": "q"},
                  return_value=result(answer="Ten\x00 days\x00."))
    body = res.json()
    assert res.status_code == 200
    assert body["answer"] == "Ten days."
    stored = cs.get_conversation(body["conversation_id"])["messages"][1]["content"]
    assert stored == body["answer"]                   # returned == persisted


def test_answer_that_is_only_nul_is_treated_as_unusable(client, temp_db):
    res, _ = post(client, {"question": "q"}, return_value=result(answer="\x00\x00"))
    assert res.status_code == 503
    assert db_rows(temp_db, "conversations") == []


def test_nul_in_a_citation_is_stored_and_returned_identically(client):
    ctx = [{"source": "a.pdf", "text": "x\x00y"}]
    res, _ = post(client, {"question": "q"}, return_value=result(context=ctx))
    stored = cs.get_conversation(res.json()["conversation_id"])["messages"][1]["sources"]
    assert stored == ctx == res.json()["context"]


def test_unicode_round_trips(client):
    q, a = "Café — 日本語 \U0001F600?", "Réponse \u2028 ok"
    res, _ = post(client, {"question": q}, return_value=result(q, a))
    msgs = cs.get_conversation(res.json()["conversation_id"])["messages"]
    assert (msgs[0]["content"], msgs[1]["content"]) == (q, a)


# --- GET / DELETE ---------------------------------------------------------------
def test_get_returns_messages_chronologically_with_metadata(client):
    cid = started("first?", "one.", CTX)
    cs.append_turn(cid, "second?", prompts.NO_ANSWER_MESSAGE, "no_answer", [])
    res = client.get(f"/conversations/{cid}")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"id", "created_at", "updated_at", "messages"}
    assert body["id"] == cid
    assert [m["content"] for m in body["messages"]] == [
        "first?", "one.", "second?", prompts.NO_ANSWER_MESSAGE]
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"] * 2
    first, answer, _, no_answer = body["messages"]
    assert first["kind"] is None and first["sources"] is None
    assert answer["kind"] == "answer" and answer["sources"] == CTX
    assert no_answer["kind"] == "no_answer"
    for m in body["messages"]:
        assert set(m) == {"role", "content", "kind", "sources", "created_at"}
        assert m["created_at"].endswith("+00:00") or m["created_at"].endswith("Z")


def test_path_traversal_style_ids_are_404(client):
    # A slash makes the path match no route at all: still a plain 404.
    assert client.get("/conversations/..%2F..%2Fetc").status_code == 404
    assert client.delete("/conversations/..%2F..%2Fetc").status_code == 404


def test_get_exposes_no_storage_internals(client):
    cid = started()
    text = client.get(f"/conversations/{cid}").text
    for leak in ("sources_json", "conversation_id", ".sqlite", "rowid"):
        assert leak not in text
    assert '"id": ' not in json.dumps(client.get(f"/conversations/{cid}").json()["messages"])


@pytest.mark.parametrize("bad", [UNKNOWN, "not-a-uuid", "abc", "1" * 40,
                                 "11111111-1111-1111-8111-111111111111"])
def test_get_unknown_or_malformed_is_404(client, bad):
    res = client.get(f"/conversations/{bad}")
    assert res.status_code == 404
    assert res.json() == {"detail": "Conversation not found."}


def test_delete_removes_the_conversation_and_its_messages(client, temp_db):
    cid = started()
    cs.append_turn(cid, "q2", "a2", "answer", CTX)
    other = started("other?", "other.")
    res = client.delete(f"/conversations/{cid}")
    assert res.status_code == 200
    assert res.json() == {"status": "deleted", "conversation_id": cid}
    assert client.get(f"/conversations/{cid}").status_code == 404
    assert cs.count_messages(cid) == 0
    assert cs.count_messages(other) == 2              # others untouched
    assert len(db_rows(temp_db, "messages")) == 2


@pytest.mark.parametrize("bad", [UNKNOWN, "not-a-uuid", "1" * 40])
def test_delete_unknown_or_malformed_is_404(client, bad):
    res = client.delete(f"/conversations/{bad}")
    assert res.status_code == 404
    assert res.json() == {"detail": "Conversation not found."}


def test_delete_twice_second_is_404(client):
    cid = started()
    assert client.delete(f"/conversations/{cid}").status_code == 200
    assert client.delete(f"/conversations/{cid}").status_code == 404


def test_chat_after_delete_is_404(client):
    cid = started()
    client.delete(f"/conversations/{cid}")
    res, ask = post(client, {"question": "q", "conversation_id": cid},
                    return_value=result())
    assert res.status_code == 404
    ask.assert_not_called()


def test_storage_errors_on_get_and_delete_are_503_without_leaks(client):
    with mock.patch.object(service.store, "get_conversation",
                           side_effect=sqlite3.DatabaseError("/secret/path")):
        res = client.get(f"/conversations/{UNKNOWN}")
    assert res.status_code == 503 and "secret" not in res.text
    with mock.patch.object(service.store, "delete_conversation",
                           side_effect=OSError("/secret/path")):
        res = client.delete(f"/conversations/{UNKNOWN}")
    assert res.status_code == 503 and "secret" not in res.text


def test_no_listing_endpoint_exists(client):
    assert client.get("/conversations/").status_code in (404, 405)
    assert client.get("/conversations").status_code in (404, 405)


def test_main_app_mounts_the_conversation_routes():
    import main
    # The OpenAPI document lists every served path whatever FastAPI version
    # builds app.routes (newer ones expose included routers without a .path).
    paths = main.app.openapi()["paths"]
    assert "/conversations/{conversation_id}" in paths and "/chat/" in paths


# --- end to end through the real graph -------------------------------------------
def test_follow_up_resolves_through_the_real_graph_and_history_stays_isolated(
        graph_env, client):
    llm, nodes_mod, graph = graph_env
    first = FakeRetriever([chunk("Employees get ten days of annual leave.", "hr.pdf")])
    second = FakeRetriever([chunk("Sick leave is five days.", "hr.pdf")])
    ok = lambda: GradingResult(grades=[ChunkGrade(index=0, relevant=True)])
    verified = AnswerVerification(grounded=True, reason="ok", unsupported_claims=[])

    llm.add(QueryAnalysis,
            QueryAnalysis(standalone_query="What is the leave policy?", was_rewritten=False),
            QueryAnalysis(standalone_query="What is the sick leave policy?",
                          was_rewritten=True))
    llm.add(GradingResult, ok(), ok())
    llm.add(AnswerVerification, verified, verified)

    answers = iter(["Ten days of annual leave.", "Five days of sick leave."])
    with mock.patch.object(nodes_mod, "generate_answer",
                           side_effect=lambda **kw: next(answers)) as gen:
        with mock.patch.object(nodes_mod, "retrieve_context", first):
            r1 = client.post("/chat/", json={"question": "What is the leave policy?"})
        cid = r1.json()["conversation_id"]
        with mock.patch.object(nodes_mod, "retrieve_context", second):
            r2 = client.post("/chat/", json={"question": "and sick leave?",
                                             "conversation_id": cid})

    assert r1.status_code == r2.status_code == 200
    assert r2.json()["conversation_id"] == cid
    assert second.queries[0][0] == "What is the sick leave policy?"

    prompts_by_schema = {}
    for name, prompt in llm.calls:
        prompts_by_schema.setdefault(name, []).append(prompt)

    # The follow-up's understanding step saw the first turn...
    assert "Ten days of annual leave." in prompts_by_schema["QueryAnalysis"][1]
    # ...but history never reached grading, generation or verification.
    for prompt in prompts_by_schema["GradingResult"][1:] + \
            prompts_by_schema["AnswerVerification"][1:]:
        assert "Ten days of annual leave." not in prompt
        assert "What is the leave policy?" not in prompt
    assert "Ten days" not in json.dumps(gen.call_args_list[1].kwargs)

    stored = cs.get_conversation(cid)["messages"]
    assert [m["content"] for m in stored] == [
        "What is the leave policy?", "Ten days of annual leave.",
        "and sick leave?", "Five days of sick leave."]
    assert stored[3]["sources"] == [{"source": "hr.pdf", "text": "Sick leave is five days."}]


# --- lone surrogates (Unicode that cannot be stored) --------------------------------
HIGH = chr(0xD800)          # real lone surrogate code points, not escaped text
LOW = chr(0xDFFF)


def raw_post(client, json_text, **patch):
    """POST a raw JSON body: the surrogate arrives as the JSON escape \\ud800,
    exactly as a browser's JSON.stringify would send it."""
    with mock.patch.object(chat_route, "ask_question", **patch) as ask:
        res = client.post("/chat/", content=json_text,
                          headers={"content-type": "application/json"})
    return res, ask


def test_the_surrogate_constants_are_real_code_points():
    assert len(HIGH) == len(LOW) == 1
    assert ord(HIGH) == 0xD800 and ord(LOW) == 0xDFFF
    with pytest.raises(UnicodeEncodeError):
        HIGH.encode("utf-8")


@pytest.mark.parametrize("escape", ["\\ud800", "\\udbff", "\\udc00", "\\udfff"])
def test_question_with_a_lone_surrogate_is_rejected_with_422(client, temp_db, escape):
    res, ask = raw_post(client, '{"question": "hello %s world"}' % escape,
                        return_value=result())
    assert res.status_code == 422
    ask.assert_not_called()                            # no model call
    assert db_rows(temp_db, "conversations") == []     # nothing stored
    assert db_rows(temp_db, "messages") == []
    assert "valid Unicode" in res.text


def test_the_422_body_is_well_formed_and_does_not_echo_the_bad_text(client):
    res, _ = raw_post(client, '{"question": "x \\ud800 y"}', return_value=result())
    assert res.status_code == 422
    detail = res.json()["detail"][0]                  # valid UTF-8 JSON, not a 500
    assert detail["loc"] == ["body", "question"]
    assert detail["input"] == "<invalid Unicode>"
    assert "ud800" not in res.text.lower()


def test_surrogate_question_for_an_existing_conversation_adds_nothing(client):
    cid = started()
    res, ask = raw_post(client, '{"question": "q \\ud83d", "conversation_id": "%s"}' % cid,
                        return_value=result())
    assert res.status_code == 422
    ask.assert_not_called()
    assert cs.count_messages(cid) == 2


def test_a_valid_surrogate_pair_escape_is_one_emoji_and_accepted(client):
    # JSON "\ud83d\ude00" decodes to ONE valid emoji in Python's json module,
    # so it is accepted: the validator must only reject LONE surrogates.
    res, _ = raw_post(client, '{"question": "hi \\ud83d\\ude00"}', return_value=result())
    assert res.status_code == 200


def test_valid_unicode_questions_are_still_accepted(client):
    q = "Café 日本語 \U0001F600 \u2028"
    res, ask = post(client, {"question": q}, return_value=result(q, "A"))
    assert res.status_code == 200
    assert cs.get_conversation(res.json()["conversation_id"])["messages"][0]["content"] == q


@pytest.mark.parametrize("bad, expected", [
    (f"bad {HIGH} high", "bad \ufffd high"),
    (f"bad {LOW} low", "bad \ufffd low"),
    (f"{HIGH}{LOW}x", "\ufffd\ufffdx"),
    (f"a\x00b{HIGH}c\x00", "ab\ufffdc"),            # NUL handling is preserved
])
def test_generated_answer_surrogates_become_the_replacement_character(client, bad, expected):
    res, _ = post(client, {"question": "q"}, return_value=result(answer=bad))
    assert res.status_code == 200
    body = res.json()
    assert body["answer"] == expected
    stored = cs.get_conversation(body["conversation_id"])["messages"][1]["content"]
    assert stored == body["answer"]                   # returned == persisted
    assert "\ufffd" in stored
    stored.encode("utf-8")                            # genuinely storable text


def test_answer_made_only_of_surrogates_does_not_fail(client):
    res, _ = post(client, {"question": "q"},
                  return_value=result(answer=HIGH + LOW + HIGH))
    assert res.status_code == 200
    assert res.json()["answer"] == "\ufffd\ufffd\ufffd"
    cid = res.json()["conversation_id"]
    assert cs.get_conversation(cid)["messages"][1]["content"] == "\ufffd\ufffd\ufffd"


def test_valid_unicode_and_emoji_in_answers_are_untouched(client):
    answer = "Réponse \U0001F600\U0001F680 日本語 \u2028 \u00e9 \U0001F1EF\U0001F1F5"
    res, _ = post(client, {"question": "q"}, return_value=result(answer=answer))
    assert res.json()["answer"] == answer
    cid = res.json()["conversation_id"]
    assert cs.get_conversation(cid)["messages"][1]["content"] == answer


def test_surrogate_answer_on_an_existing_conversation_is_saved_identically(client):
    cid = started()
    res, _ = post(client, {"question": "q2", "conversation_id": cid},
                  return_value=result(answer=f"x{HIGH}y"))
    assert res.status_code == 200
    msgs = cs.get_conversation(cid)["messages"]
    assert msgs[-1]["content"] == res.json()["answer"] == "x\ufffdy"


def test_storable_answer_unit_behaviour():
    f = service.storable_answer
    assert f("plain") == "plain"
    assert f(f"{HIGH}") == "\ufffd"
    assert f("a\x00") == "a"
    assert f("\U0001F600") == "\U0001F600"
    with pytest.raises(service.EmptyAnswer):
        f("\x00\x00")                                  # still empty after cleaning
    with pytest.raises(service.EmptyAnswer):
        f("  \n ")
