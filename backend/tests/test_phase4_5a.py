"""Phase 4.5A tests: validation handler, startup readiness, resource limits,
storage error classification, canonical ids, citation persistence.

Everything goes through the real application object (main.app) and a
temporary SQLite database per test."""
import json
import logging
import sqlite3
import threading
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import api_errors
import main
from agent import prompts
from database import conversation_store as cs
from models.schemas import MAX_QUESTION_CHARS
from routes import chat as chat_route
from services import conversation_service as service

CTX = [{"source": "hr.pdf", "text": "Ten days of leave."}]
SECRET = "/secret/path/db.sqlite3"
UNKNOWN = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    path = tmp_path / "conversations.sqlite3"
    monkeypatch.setenv("CONVERSATION_DB_PATH", str(path))
    monkeypatch.setattr(cs, "_initialized", set())
    return path


@pytest.fixture()
def client(temp_db):
    # Entering the context runs the real lifespan (startup initialization),
    # against the temporary database.
    with TestClient(main.app, raise_server_exceptions=False) as test_client:
        yield test_client


def result(question="q", answer="A", context=CTX):
    return {"question": question, "answer": answer, "context": context}


def raw_post(client, body, **patch):
    """POST raw JSON text, so JSON escapes such as \\ud800 reach the server."""
    patch.setdefault("return_value", result())
    with mock.patch.object(chat_route, "ask_question", **patch) as ask:
        res = client.post("/chat/", content=body.encode("ascii"),
                          headers={"content-type": "application/json"})
    return res, ask


def post(client, body, **patch):
    patch.setdefault("return_value", result())
    with mock.patch.object(chat_route, "ask_question", **patch) as ask:
        res = client.post("/chat/", json=body)
    return res, ask


def started(client, question="first"):
    res, _ = post(client, {"question": question})
    assert res.status_code == 200
    return res.json()["conversation_id"]


def db_count(temp_db, table):
    if not temp_db.exists():
        return 0
    with sqlite3.connect(temp_db) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def assert_clean_422(res, *, locs):
    """A well-formed, encodable 422 that echoes no surrogate text."""
    assert res.status_code == 422, res.text
    res.content.decode("utf-8")                       # real UTF-8
    detail = res.json()["detail"]
    assert [tuple(e["loc"]) for e in detail] == locs
    for error in detail:
        assert error["type"] and error["msg"]
        assert "ctx" not in error and "url" not in error
    assert "ud800" not in res.text.lower() and "\\udc" not in res.text.lower()
    return detail


# === 2. validation handler =====================================================
def test_handler_is_installed_on_the_real_app():
    assert main.app.exception_handlers  # includes RequestValidationError
    from fastapi.exceptions import RequestValidationError
    assert main.app.exception_handlers[RequestValidationError] \
        is api_errors.request_validation_handler


def test_surrogate_in_question_is_a_clean_422(client, temp_db):
    res, ask = raw_post(client, '{"question": "a \\ud800 b"}')
    detail = assert_clean_422(res, locs=[("body", "question")])
    assert detail[0]["input"] == "<invalid Unicode>"
    assert "valid Unicode" in detail[0]["msg"]
    ask.assert_not_called()
    assert db_count(temp_db, "conversations") == 0


@pytest.mark.parametrize("escape", ["\\ud800", "\\udbff", "\\udc00", "\\udfff"])
def test_surrogate_in_conversation_id_is_404_not_500(client, escape):
    res, ask = raw_post(client, '{"question": "q", "conversation_id": "x%s"}' % escape)
    assert res.status_code == 404
    assert res.json() == {"detail": "Conversation not found."}
    ask.assert_not_called()


@pytest.mark.parametrize("body", [
    '{"question": ["\\ud800"]}',                         # list instead of text
    '{"question": {"k\\ud800": "v\\udc00"}}',            # surrogates in keys too
    '{"question": 5, "conversation_id": ["\\ud800"]}',
])
def test_wrong_type_containing_a_surrogate_is_a_clean_422(client, body):
    res, ask = raw_post(client, body)
    assert res.status_code == 422
    res.content.decode("utf-8")
    assert "ud800" not in res.text.lower() and "udc00" not in res.text.lower()
    for error in res.json()["detail"]:
        assert error["type"] and error["msg"] and error["loc"][0] == "body"
        assert "ctx" not in error and "url" not in error
        assert error.get("input", "<invalid Unicode>") in ("<invalid Unicode>", 5)
    ask.assert_not_called()


def test_wrong_type_conversation_id_with_surrogate(client):
    res, ask = raw_post(client, '{"question": "q", "conversation_id": {"a": "\\ud800"}}')
    detail = assert_clean_422(res, locs=[("body", "conversation_id")])
    assert detail[0]["input"] == "<invalid Unicode>"
    ask.assert_not_called()


def test_multiple_invalid_fields_in_one_request(client):
    res, ask = raw_post(
        client, '{"question": "\\ud800 x", "conversation_id": ["\\udfff"]}')
    detail = assert_clean_422(
        res, locs=[("body", "question"), ("body", "conversation_id")])
    assert [e["input"] for e in detail] == ["<invalid Unicode>"] * 2
    ask.assert_not_called()


def test_body_that_is_a_bare_surrogate_string(client):
    res, _ = raw_post(client, '"\\ud800"')
    assert res.status_code == 422
    res.content.decode("utf-8")
    assert "ud800" not in res.text.lower()


def test_malformed_json_with_a_surrogate_is_a_clean_422(client):
    res, ask = raw_post(client, '{"question": "\\ud800')
    assert res.status_code == 422
    res.content.decode("utf-8")
    ask.assert_not_called()


def test_422_keeps_location_message_and_type_for_ordinary_errors(client):
    res, _ = raw_post(client, '{"question": 7}')
    assert res.status_code == 422
    (error,) = res.json()["detail"]
    assert error["loc"] == ["body", "question"]
    assert error["type"] == "string_type"
    assert "string" in error["msg"].lower()


def test_missing_field_and_blank_question_are_still_422(client):
    assert raw_post(client, "{}")[0].status_code == 422
    res, ask = raw_post(client, '{"question": "   "}')
    assert res.status_code == 422 and "blank" in res.text
    ask.assert_not_called()


def test_nul_in_question_is_still_422(client):
    res, ask = raw_post(client, '{"question": "a\\u0000b"}')
    assert res.status_code == 422 and "NUL" in res.text
    ask.assert_not_called()


def test_handler_never_includes_exception_objects_or_long_input():
    errors = [{
        "type": "value_error", "loc": ("body", 0, "k\ud800"),
        "msg": "bad \ud800", "input": "x" * 5000,
        "ctx": {"error": ValueError(SECRET)}, "url": "https://x",
    }]
    out = api_errors.sanitized_errors(errors)
    assert out == [{"type": "value_error", "loc": ["body", 0, "k\ufffd"],
                    "msg": "bad \ufffd"}]
    json.dumps(out).encode("utf-8")
    assert SECRET not in json.dumps(out)


# === 4. question length ========================================================
def test_the_question_limit_is_a_documented_constant():
    assert MAX_QUESTION_CHARS == 10_000


def test_oversized_question_is_422_before_any_model_call(client, temp_db):
    res, ask = post(client, {"question": "x" * (MAX_QUESTION_CHARS + 1)})
    assert res.status_code == 422
    assert str(MAX_QUESTION_CHARS) in res.text
    assert len(res.text) < 1000                        # the huge input is not echoed
    ask.assert_not_called()
    assert db_count(temp_db, "conversations") == 0


def test_question_at_the_limit_is_accepted(client):
    res, ask = post(client, {"question": "x" * MAX_QUESTION_CHARS})
    assert res.status_code == 200
    ask.assert_called_once()


def test_the_limit_counts_characters_not_bytes(client):
    res, _ = post(client, {"question": "é" * MAX_QUESTION_CHARS})
    assert res.status_code == 200                      # 20,000 bytes, 10,000 chars
    res, _ = post(client, {"question": "😀" * MAX_QUESTION_CHARS})
    assert res.status_code == 200                      # one code point each
    res, _ = post(client, {"question": "😀" * (MAX_QUESTION_CHARS + 1)})
    assert res.status_code == 422


def test_oversized_question_on_an_existing_conversation_adds_nothing(client, temp_db):
    cid = started(client)
    before = db_count(temp_db, "messages")
    res, ask = post(client, {"question": "x" * 20_000, "conversation_id": cid})
    assert res.status_code == 422
    ask.assert_not_called()
    assert db_count(temp_db, "messages") == before


# === 3. startup readiness ======================================================
def test_startup_creates_the_database_in_the_configured_temp_path(temp_db):
    assert not temp_db.exists()                        # importing main did nothing
    with TestClient(main.app):
        assert temp_db.exists()
        with sqlite3.connect(temp_db) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA user_version").fetchone()[0] == cs.SCHEMA_VERSION
    assert cs.get_db_path() == temp_db.resolve()


def test_startup_initializes_exactly_once_and_requests_do_not_reinitialize(client):
    real = cs._initialize_database
    with mock.patch.object(cs, "_initialize_database", wraps=real) as init:
        started(client)
        client.get(f"/conversations/{UNKNOWN}")
    init.assert_not_called()                           # already done at startup


def test_startup_calls_init_db_once(temp_db):
    with mock.patch.object(cs, "init_db", wraps=cs.init_db) as init:
        with TestClient(main.app):
            pass
    assert init.call_count == 1


def test_startup_is_safe_to_repeat(temp_db):
    for _ in range(2):
        with TestClient(main.app) as c:
            assert c.get("/health").status_code == 200


def test_startup_fails_clearly_when_the_path_is_unusable(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("CONVERSATION_DB_PATH", str(blocker / "sub" / "c.sqlite3"))
    with pytest.raises(RuntimeError) as info:
        with TestClient(main.app):
            pass
    assert "conversation database could not be initialized" in str(info.value)
    assert cs.DB_PATH_ENV in str(info.value)


def test_startup_fails_without_wal(temp_db):
    with mock.patch.object(cs, "_initialize_database",
                           side_effect=cs.WalUnavailable("no wal here")):
        with pytest.raises(RuntimeError, match="WalUnavailable"):
            with TestClient(main.app):
                pass


def test_startup_fails_for_a_newer_schema_and_leaves_the_file_untouched(temp_db):
    with sqlite3.connect(temp_db) as conn:
        conn.execute(f"PRAGMA user_version = {cs.SCHEMA_VERSION + 1}")
    before = temp_db.read_bytes()
    with pytest.raises(RuntimeError, match="UnsupportedSchemaVersion"):
        with TestClient(main.app):
            pass
    assert temp_db.read_bytes() == before


def test_a_failed_startup_serves_nothing_and_calls_no_model(temp_db):
    with mock.patch.object(cs, "init_db", side_effect=OSError("boom")):
        with mock.patch.object(chat_route, "ask_question") as ask:
            with pytest.raises(RuntimeError):
                with TestClient(main.app):
                    pass
    ask.assert_not_called()


def test_startup_failure_is_logged_critical(temp_db, caplog):
    with mock.patch.object(cs, "init_db", side_effect=OSError("boom")):
        with caplog.at_level(logging.CRITICAL):
            with pytest.raises(RuntimeError):
                with TestClient(main.app):
                    pass
    assert any(r.levelno == logging.CRITICAL for r in caplog.records)


# === 4. conversation turn limit ================================================
def fill(conversation_id, turns):
    for i in range(turns):
        cs.append_turn(conversation_id, f"q{i}", f"a{i}", "answer", [])


def test_the_limit_is_100_turns():
    assert cs.MAX_TURNS_PER_CONVERSATION == 100


def test_turn_100_is_accepted_and_turn_101_refused_without_changes(client, temp_db):
    cid = cs.start_conversation("q0", "a0", "answer", [])
    fill(cid, cs.MAX_TURNS_PER_CONVERSATION - 1)
    assert cs.count_turns(cid) == 100 and cs.count_messages(cid) == 200
    with pytest.raises(cs.ConversationFull):
        cs.append_turn(cid, "one too many", "x", "answer", [])
    assert cs.count_messages(cid) == 200               # nothing partial, nothing deleted
    assert cs.get_recent_messages(cid, 1)[0]["content"] == "a98"


def test_full_conversation_is_409_before_any_model_call(client):
    cid = cs.start_conversation("q0", "a0", "answer", [])
    fill(cid, cs.MAX_TURNS_PER_CONVERSATION - 1)
    res, ask = post(client, {"question": "more", "conversation_id": cid})
    assert res.status_code == 409
    assert "maximum length" in res.json()["detail"]
    ask.assert_not_called()
    assert cs.count_messages(cid) == 200


def test_limit_reached_while_generating_is_409_and_saves_nothing(client):
    cid = cs.start_conversation("q0", "a0", "answer", [])
    fill(cid, cs.MAX_TURNS_PER_CONVERSATION - 1)
    with mock.patch.object(service, "load_history", return_value=[]):
        res, ask = post(client, {"question": "late", "conversation_id": cid})
    ask.assert_called_once()                            # generation did run
    assert res.status_code == 409
    assert cs.count_messages(cid) == 200


def test_the_last_free_turn_succeeds_through_the_api(client, monkeypatch):
    monkeypatch.setattr(cs, "MAX_TURNS_PER_CONVERSATION", 3)
    cid = started(client)
    for _ in range(2):
        res, _ = post(client, {"question": "next", "conversation_id": cid})
        assert res.status_code == 200
    res, ask = post(client, {"question": "next", "conversation_id": cid})
    assert res.status_code == 409
    ask.assert_not_called()


def test_concurrent_appends_cannot_exceed_the_limit(client, monkeypatch):
    monkeypatch.setattr(cs, "MAX_TURNS_PER_CONVERSATION", 6)
    cid = cs.start_conversation("q", "a", "answer", [])
    fill(cid, 3)                                        # 4 of 6 turns used
    workers = 10
    barrier = threading.Barrier(workers)
    outcomes = []

    def attempt(i):
        barrier.wait()
        try:
            cs.append_turn(cid, f"c{i}", f"r{i}", "answer", [])
            outcomes.append("ok")
        except cs.ConversationFull:
            outcomes.append("full")
        except Exception as exc:                        # pragma: no cover
            outcomes.append(repr(exc))

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(workers)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert sorted(outcomes) == ["full"] * 8 + ["ok"] * 2
    assert cs.count_turns(cid) == 6 and cs.count_messages(cid) == 12
    roles = [m["role"] for m in cs.get_recent_messages(cid, 50)]
    assert roles == ["user", "assistant"] * 6           # every turn whole


def test_concurrent_http_requests_cannot_exceed_the_limit(client, monkeypatch):
    monkeypatch.setattr(cs, "MAX_TURNS_PER_CONVERSATION", 3)
    cid = cs.start_conversation("q", "a", "answer", [])
    statuses = []
    barrier = threading.Barrier(6)

    def attempt():
        barrier.wait()
        statuses.append(client.post(
            "/chat/", json={"question": "q", "conversation_id": cid}).status_code)

    with mock.patch.object(chat_route, "ask_question", return_value=result()):
        threads = [threading.Thread(target=attempt) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]

    assert statuses.count(200) == 2 and statuses.count(409) == 4
    assert cs.count_turns(cid) == 3


# === 4. GET bound ==============================================================
def legacy_conversation(temp_db, turns):
    """A conversation larger than the limit, as an older version could write."""
    cid = cs.start_conversation("q0", "a0", "answer", [])
    rows = []
    for i in range(1, turns):
        rows.append((cid, "user", f"q{i}", None, None, f"2026-01-01T00:00:{i:02d}"))
        rows.append((cid, "assistant", f"a{i}", "answer", "[]", f"2026-01-01T00:00:{i:02d}"))
    with sqlite3.connect(temp_db) as conn:
        conn.executemany(
            "INSERT INTO messages (conversation_id, role, content, kind, "
            "sources_json, created_at) VALUES (?,?,?,?,?,?)", rows)
    return cid


def test_get_never_returns_more_than_the_limit_and_keeps_order(client, temp_db):
    cid = legacy_conversation(temp_db, 150)             # 300 messages stored
    assert cs.count_messages(cid) == 300
    body = client.get(f"/conversations/{cid}").json()
    assert len(body["messages"]) == 200
    contents = [m["content"] for m in body["messages"]]
    assert contents[0] == "q50" and contents[-1] == "a149"   # newest window, oldest first
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"] * 100
    assert set(body) == {"id", "created_at", "updated_at", "messages"}


def test_oversized_legacy_conversation_cannot_grow_but_can_be_deleted(client, temp_db):
    cid = legacy_conversation(temp_db, 150)
    res, ask = post(client, {"question": "more", "conversation_id": cid})
    assert res.status_code == 409
    ask.assert_not_called()
    assert client.delete(f"/conversations/{cid}").status_code == 200


def test_small_conversations_are_returned_whole(client):
    cid = started(client)
    assert len(client.get(f"/conversations/{cid}").json()["messages"]) == 2


# === 5. storage error classification ===========================================
TRANSIENT = [
    sqlite3.OperationalError(f"database is locked {SECRET}"),
    sqlite3.OperationalError(f"disk I/O error {SECRET}"),
    sqlite3.DatabaseError(f"file is not a database {SECRET}"),
    PermissionError(SECRET),
    OSError(SECRET),
    cs.WalUnavailable(SECRET),
    cs.UnsupportedSchemaVersion(SECRET),
]
DEFECTS = [
    sqlite3.IntegrityError(f"UNIQUE constraint failed {SECRET}"),
    sqlite3.ProgrammingError(f"bad bindings {SECRET}"),
    sqlite3.InterfaceError(SECRET),
    sqlite3.DataError(SECRET),
    sqlite3.NotSupportedError(SECRET),
]


def test_classification_predicate():
    assert all(service.is_storage_unavailable(e) for e in TRANSIENT)
    assert not any(service.is_storage_unavailable(e) for e in DEFECTS)
    assert not service.is_storage_unavailable(ValueError("x"))
    assert not service.is_storage_unavailable(service.ConversationNotFound("x"))


@pytest.mark.parametrize("failure", TRANSIENT, ids=lambda e: type(e).__name__)
def test_transient_storage_failures_are_503_on_every_endpoint(client, failure):
    with mock.patch.object(service.store, "get_conversation", side_effect=failure):
        res = client.get(f"/conversations/{UNKNOWN}")
    assert res.status_code == 503 and "secret" not in res.text
    with mock.patch.object(service.store, "delete_conversation", side_effect=failure):
        res = client.delete(f"/conversations/{UNKNOWN}")
    assert res.status_code == 503 and "secret" not in res.text
    with mock.patch.object(service.store, "start_conversation", side_effect=failure):
        res, _ = post(client, {"question": "q"})
    assert res.status_code == 503 and "secret" not in res.text
    assert "temporarily unavailable" in res.json()["detail"]


@pytest.mark.parametrize("failure", DEFECTS, ids=lambda e: type(e).__name__)
def test_defects_are_a_generic_500_not_a_503_and_leak_nothing(client, failure):
    with mock.patch.object(service.store, "get_conversation", side_effect=failure):
        res = client.get(f"/conversations/{UNKNOWN}")
    assert res.status_code == 500
    assert "secret" not in res.text and "unavailable" not in res.text.lower()
    with mock.patch.object(service.store, "start_conversation", side_effect=failure):
        res, _ = post(client, {"question": "q"})
    assert res.status_code == 500 and "secret" not in res.text


def test_defects_are_logged_with_detail_on_the_server(client, caplog):
    with caplog.at_level(logging.ERROR):
        with mock.patch.object(service.store, "get_conversation",
                               side_effect=sqlite3.IntegrityError(SECRET)):
            client.get(f"/conversations/{UNKNOWN}")
    assert SECRET in caplog.text and "IntegrityError" in caplog.text


def test_transient_failures_are_logged_with_detail_on_the_server(client, caplog):
    with caplog.at_level(logging.ERROR):
        with mock.patch.object(service.store, "get_conversation",
                               side_effect=sqlite3.OperationalError(SECRET)):
            client.get(f"/conversations/{UNKNOWN}")
    assert SECRET in caplog.text


def test_storage_failure_loading_history_is_503_without_a_model_call(client):
    cid = started(client)
    with mock.patch.object(service.store, "conversation_exists",
                           side_effect=sqlite3.OperationalError(SECRET)):
        res, ask = post(client, {"question": "q", "conversation_id": cid})
    assert res.status_code == 503 and "secret" not in res.text
    ask.assert_not_called()


def test_integrity_error_while_saving_leaves_nothing_behind(client, temp_db):
    with mock.patch.object(cs, "_insert_message",
                           side_effect=sqlite3.IntegrityError(SECRET)):
        res, _ = post(client, {"question": "q"})
    assert res.status_code == 500 and "secret" not in res.text
    assert db_count(temp_db, "conversations") == 0
    assert db_count(temp_db, "messages") == 0


def test_a_real_locked_database_is_503(client, temp_db, monkeypatch):
    cid = started(client)
    monkeypatch.setattr(cs, "BUSY_TIMEOUT_SECONDS", 0.05)
    blocker = sqlite3.connect(temp_db, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        res, _ = post(client, {"question": "q", "conversation_id": cid})
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert res.status_code == 503
    assert "locked" not in res.text and str(temp_db) not in res.text


# === 6. canonical ids ==========================================================
def test_ids_are_canonical_everywhere(client):
    cid = started(client)
    upper = cid.upper()
    assert upper != cid

    res, ask = post(client, {"question": "again", "conversation_id": upper})
    assert res.status_code == 200
    assert res.json()["conversation_id"] == cid          # lowercase, same row
    ask.assert_called_once()
    assert cs.count_turns(cid) == 2

    got = client.get(f"/conversations/{upper}").json()
    assert got["id"] == cid and len(got["messages"]) == 4

    res = client.delete(f"/conversations/{upper}")
    assert res.status_code == 200
    assert res.json() == {"status": "deleted", "conversation_id": cid}
    assert client.get(f"/conversations/{cid}").status_code == 404


def test_a_bare_hex_id_is_accepted_and_returned_hyphenated(client):
    cid = started(client)
    res = client.get(f"/conversations/{cid.replace('-', '').upper()}")
    assert res.status_code == 200 and res.json()["id"] == cid


@pytest.mark.parametrize("variant", [
    lambda c: "{" + c + "}",
    lambda c: "urn:uuid:" + c,
    lambda c: " " + c,
    lambda c: c + " ",
    lambda c: c[:8] + "_" + c[9:],
    lambda c: c[:-1],
    lambda c: "",
])
def test_non_canonical_spellings_are_404(client, variant):
    cid = started(client)
    spelled = variant(cid)
    assert client.get(f"/conversations/{spelled}").status_code in (404, 405)
    res, ask = post(client, {"question": "q", "conversation_id": spelled})
    assert res.status_code == 404
    ask.assert_not_called()


def test_unknown_and_malformed_ids_keep_the_404_contract(client):
    for bad in (UNKNOWN, "nope", "../x", "00000000-0000-0000-0000-000000000000"):
        assert client.get(f"/conversations/{bad}").status_code == 404
        assert client.delete(f"/conversations/{bad}").status_code == 404
        res, ask = post(client, {"question": "q", "conversation_id": bad})
        assert res.status_code == 404 and res.json() == {
            "detail": "Conversation not found."}
        ask.assert_not_called()


# === 6. no-answer source convention ============================================
def test_assistant_messages_always_have_a_source_list_and_users_have_none(client):
    res, _ = post(client, {"question": "q"},
                  return_value=result(answer=prompts.NO_ANSWER_MESSAGE, context=[]))
    assert res.json()["context"] == []
    cid = res.json()["conversation_id"]
    user, assistant = client.get(f"/conversations/{cid}").json()["messages"]
    assert user["sources"] is None and user["kind"] is None
    assert assistant["sources"] == [] and assistant["kind"] == "no_answer"


def test_assistant_message_with_no_recorded_sources_reads_as_empty_list(client):
    cid = cs.start_conversation("q", "a", "answer", None)   # sources_json NULL
    assert cs.get_conversation(cid)["messages"][1]["sources"] is None
    user, assistant = client.get(f"/conversations/{cid}").json()["messages"]
    assert user["sources"] is None and assistant["sources"] == []


def test_answer_messages_keep_their_citations(client):
    res, _ = post(client, {"question": "q"})
    cid = res.json()["conversation_id"]
    assert client.get(f"/conversations/{cid}").json()["messages"][1]["sources"] == CTX


# === 7. citation persistence ===================================================
def test_surrogates_in_citations_are_repaired_identically_in_response_and_storage(
        client):
    context = [
        {"source": "bad\ud800name.pdf", "text": "left \udc00 right"},
        {"source": "ok.pdf", "text": "fine 😀 日本語 é"},
    ]
    res, _ = post(client, {"question": "q"}, return_value=result(context=context))
    assert res.status_code == 200
    res.content.decode("utf-8")
    expected = [
        {"source": "bad\ufffdname.pdf", "text": "left \ufffd right"},
        {"source": "ok.pdf", "text": "fine 😀 日本語 é"},
    ]
    assert res.json()["context"] == expected
    cid = res.json()["conversation_id"]
    assert cs.get_conversation(cid)["messages"][1]["sources"] == expected
    assert client.get(f"/conversations/{cid}").json()["messages"][1]["sources"] == expected


def test_valid_citations_are_untouched_and_none_is_dropped(client):
    context = [{"source": f"s{i}.pdf", "text": f"text {i} \x00 nul"} for i in range(5)]
    res, _ = post(client, {"question": "q"}, return_value=result(context=context))
    assert res.json()["context"] == context              # NUL still round-trips
    cid = res.json()["conversation_id"]
    assert cs.get_conversation(cid)["messages"][1]["sources"] == context


def test_surrogate_citations_on_an_existing_conversation(client):
    cid = started(client)
    res, _ = post(client, {"question": "q", "conversation_id": cid},
                  return_value=result(context=[{"source": "a", "text": "\ud83d"}]))
    assert res.status_code == 200
    assert res.json()["context"] == [{"source": "a", "text": "\ufffd"}]
    assert cs.count_turns(cid) == 2


def test_malformed_citation_entries_cannot_fail_the_request(client, caplog):
    context = [
        {"source": "good.pdf", "text": "kept"},
        "not a mapping",
        {"source": None, "text": 42},
        {"text": "no source"},
    ]
    with caplog.at_level(logging.WARNING):
        res, _ = post(client, {"question": "q"}, return_value=result(context=context))
    assert res.status_code == 200
    assert res.json()["context"] == [
        {"source": "good.pdf", "text": "kept"},
        {"source": "unknown", "text": "42"},
        {"source": "unknown", "text": "no source"},
    ]
    assert "malformed citation" in caplog.text


def test_storable_context_unit_behaviour():
    assert service.storable_context(None) == []
    assert service.storable_context([]) == []
    assert service.storable_context(CTX) == CTX
    assert service.storable_context(CTX) is not CTX


def test_the_store_rejects_unencodable_citations_cleanly(temp_db):
    cid = cs.start_conversation("q", "a", "answer", [])
    before = cs.count_messages(cid)
    with pytest.raises(ValueError, match="valid Unicode"):
        cs.append_turn(cid, "q", "a", "answer", [{"source": "s", "text": "\ud800"}])
    with pytest.raises(ValueError, match="valid Unicode"):
        cs.append_turn(cid, "q\ud800", "a", "answer", [])
    assert cs.count_messages(cid) == before
