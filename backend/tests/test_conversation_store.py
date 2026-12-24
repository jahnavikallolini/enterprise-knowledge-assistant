"""Conversation store: schema, atomic turns, concurrency, path handling, isolation."""
import json
import multiprocessing
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

import conftest
from database import conversation_store as cs

SRC = [{"source": "hr.pdf", "text": "Employees receive 20 days of leave."}]


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """A fresh, isolated database file for each test."""
    path = tmp_path / "nested" / "dir" / "conversations.sqlite3"
    monkeypatch.setenv(cs.DB_PATH_ENV, str(path))
    return path


def raw(path):
    conn = sqlite3.connect(str(path), timeout=5)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def rows(path, sql, *args):
    with closing(raw(path)) as conn:
        return conn.execute(sql, args).fetchall()


def table_counts(path):
    return (rows(path, "SELECT COUNT(*) FROM conversations")[0][0],
            rows(path, "SELECT COUNT(*) FROM messages")[0][0])


# --- initialization and schema ------------------------------------------------
def test_init_creates_directories_file_and_schema(db):
    assert not db.parent.exists()
    assert cs.init_db() == db
    assert db.is_file()
    names = {r[0] for r in rows(
        db, "SELECT name FROM sqlite_master WHERE type IN ('table','index')")}
    assert {"conversations", "messages", "idx_messages_conversation"} <= names
    assert rows(db, "PRAGMA user_version")[0][0] == cs.SCHEMA_VERSION
    assert rows(db, "PRAGMA journal_mode")[0][0] == "wal"


def test_init_is_idempotent_and_keeps_data(db):
    cid = cs.start_conversation("q", "a", "answer")
    cs.init_db()
    cs.init_db()
    assert cs.count_messages(cid) == 2


def test_connections_enforce_foreign_keys(db):
    cs.init_db()
    with closing(cs._open(db)) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_messages_table_has_no_place_for_internals(db):
    cs.init_db()
    columns = [r[1] for r in rows(db, "PRAGMA table_info(messages)")]
    assert columns == ["id", "conversation_id", "role", "content", "kind",
                       "sources_json", "created_at"]
    columns = [r[1] for r in rows(db, "PRAGMA table_info(conversations)")]
    assert columns == ["id", "created_at", "updated_at"]


@pytest.mark.parametrize("values", [
    ("system", "x", None, None),                 # bad role
    ("user", "x", "answer", None),               # user cannot have a kind
    ("user", "x", None, "[]"),                   # user cannot have citations
    ("assistant", "x", "draft", None),           # bad kind
    ("assistant", "", "answer", None),           # empty content
    ("assistant", None, "answer", None),         # NULL content
    ("assistant", "x", "answer", "not json{"),   # invalid JSON
])
def test_schema_constraints_reject_bad_rows(db, values):
    cid = cs.start_conversation("q", "a", "answer")
    with closing(raw(db)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, kind, "
                "sources_json, created_at) VALUES (?,?,?,?,?, 't')",
                (cid, *values))


def test_assistant_row_with_valid_kind_and_json_is_accepted(db):
    cid = cs.start_conversation("q", "a", "answer")
    with closing(raw(db)) as conn:
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, kind, "
            "sources_json, created_at) VALUES (?, 'assistant', 'x', 'no_answer', "
            "'[]', 't')", (cid,))
        conn.commit()
    assert cs.count_messages(cid) == 3


def test_foreign_key_rejects_orphan_message(db):
    cs.init_db()
    with closing(raw(db)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, created_at)"
                " VALUES (?, 'user', 'x', 't')", (str(uuid.uuid4()),))


# --- ids -------------------------------------------------------------------------
def test_conversation_ids_are_unique_uuid4():
    ids = {cs.generate_conversation_id() for _ in range(2000)}
    assert len(ids) == 2000
    assert all(uuid.UUID(i).version == 4 and i == str(uuid.UUID(i)) for i in ids)


def test_start_conversation_returns_distinct_valid_ids(db):
    a = cs.start_conversation("q1", "a1", "answer")
    b = cs.start_conversation("q2", "a2", "answer")
    assert a != b
    assert uuid.UUID(a).version == 4 and uuid.UUID(b).version == 4
    assert table_counts(db) == (2, 4)


@pytest.mark.parametrize("bad", [
    "", "abc", "123", "' OR 1=1 --", "../../etc/passwd", None, 5,
    str(uuid.uuid1()),                         # valid UUID, wrong version
    "00000000-0000-0000-0000-000000000000",
])
def test_malformed_ids_are_rejected_everywhere(db, bad):
    for call in (cs.get_conversation, cs.delete_conversation,
                 cs.count_messages, cs.conversation_exists,
                 lambda i: cs.get_recent_messages(i, 5),
                 lambda i: cs.append_turn(i, "q", "a", "answer")):
        with pytest.raises(cs.InvalidConversationId):
            call(bad)


def test_unknown_but_valid_id_is_not_an_error(db):
    unknown = str(uuid.uuid4())
    assert cs.get_conversation(unknown) is None
    assert cs.delete_conversation(unknown) is False
    assert cs.count_messages(unknown) == 0
    assert cs.get_recent_messages(unknown, 5) == []
    assert cs.conversation_exists(unknown) is False


def test_uppercase_id_is_normalised(db):
    cid = cs.start_conversation("q", "a", "answer")
    assert cs.get_conversation(cid.upper())["id"] == cid
    cs.append_turn(cid.upper(), "q2", "a2", "answer")
    assert cs.count_messages(cid) == 4


# --- saving and loading turns -----------------------------------------------------
def test_save_and_load_a_complete_turn(db):
    cid = cs.start_conversation("How many days?", "20 days.", "answer", SRC)
    conv = cs.get_conversation(cid)
    assert conv["id"] == cid
    assert conv["created_at"] and conv["updated_at"]
    user, assistant = conv["messages"]
    assert (user["role"], user["content"], user["kind"], user["sources"]) == \
        ("user", "How many days?", None, None)
    assert (assistant["role"], assistant["content"], assistant["kind"]) == \
        ("assistant", "20 days.", "answer")
    assert assistant["sources"] == SRC
    assert user["id"] < assistant["id"]


def test_append_turn_extends_conversation_and_bumps_updated_at(db):
    cid = cs.start_conversation("q1", "a1", "answer", SRC)
    before = cs.get_conversation(cid)
    cs.append_turn(cid, "q2", "a2", "no_answer")
    after = cs.get_conversation(cid)
    assert [m["content"] for m in after["messages"]] == ["q1", "a1", "q2", "a2"]
    assert after["messages"][3]["kind"] == "no_answer"
    assert after["messages"][3]["sources"] is None
    assert after["created_at"] == before["created_at"]
    assert after["updated_at"] > before["updated_at"]


def test_citations_store_only_source_and_text(db):
    noisy = [{"source": "a.pdf", "text": "t", "distance": 0.42, "extra": 1}]
    cid = cs.start_conversation("q", "a", "answer", noisy)
    stored = rows(db, "SELECT sources_json FROM messages "
                      "WHERE role='assistant'")[0][0]
    assert json.loads(stored) == [{"source": "a.pdf", "text": "t"}]
    assert "distance" not in stored
    assert cs.get_conversation(cid)["messages"][1]["sources"] == [
        {"source": "a.pdf", "text": "t"}]


def test_empty_citation_list_is_distinct_from_none(db):
    cid = cs.start_conversation("q", "a", "no_answer", [])
    assert cs.get_conversation(cid)["messages"][1]["sources"] == []


def test_text_is_stored_literally_and_unicode_survives(db):
    nasty = "Robert'); DROP TABLE messages;-- \u2028 日本語"
    cid = cs.start_conversation(nasty, nasty * 50, "answer",
                                [{"source": nasty, "text": nasty}])
    msgs = cs.get_conversation(cid)["messages"]
    assert msgs[0]["content"] == nasty
    assert msgs[1]["content"] == nasty * 50
    assert msgs[1]["sources"] == [{"source": nasty, "text": nasty}]
    assert table_counts(db) == (1, 2)


# --- ordering, limit, count ----------------------------------------------------------
def make_conversation(n_turns):
    cid = cs.start_conversation("q0", "a0", "answer")
    for i in range(1, n_turns):
        cs.append_turn(cid, f"q{i}", f"a{i}", "answer")
    return cid


def test_recent_messages_are_chronological_and_respect_limit(db):
    cid = make_conversation(5)                       # 10 messages: q0 a0 ... q4 a4
    assert [m["content"] for m in cs.get_recent_messages(cid, 4)] == \
        ["q3", "a3", "q4", "a4"]
    assert [m["content"] for m in cs.get_recent_messages(cid, 1)] == ["a4"]
    assert [m["content"] for m in cs.get_recent_messages(cid, 3)] == \
        ["a3", "q4", "a4"]
    all_msgs = cs.get_recent_messages(cid, 100)
    assert len(all_msgs) == 10
    assert [m["id"] for m in all_msgs] == sorted(m["id"] for m in all_msgs)
    assert [m["content"] for m in all_msgs][:2] == ["q0", "a0"]


@pytest.mark.parametrize("bad", [0, -1, True, "3", None, 2.5])
def test_invalid_limits_are_rejected(db, bad):
    cid = make_conversation(1)
    with pytest.raises(ValueError):
        cs.get_recent_messages(cid, bad)       # -1 would mean "no limit" in SQLite


def test_conversations_do_not_see_each_others_messages(db):
    a = make_conversation(2)
    b = cs.start_conversation("other", "reply", "answer")
    assert [m["content"] for m in cs.get_recent_messages(b, 10)] == ["other", "reply"]
    assert cs.count_messages(a) == 4


def test_count_messages(db):
    cid = cs.start_conversation("q", "a", "answer")
    assert cs.count_messages(cid) == 2
    cs.append_turn(cid, "q2", "a2", "answer")
    assert cs.count_messages(cid) == 4


# --- deletion ---------------------------------------------------------------------------
def test_delete_cascades_to_messages_only_for_that_conversation(db):
    a = make_conversation(3)
    b = make_conversation(2)
    assert cs.delete_conversation(a) is True
    assert cs.get_conversation(a) is None
    assert rows(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", a) \
        == [(0,)]
    assert cs.count_messages(b) == 4
    assert table_counts(db) == (1, 4)
    assert cs.delete_conversation(a) is False


# --- validation leaves nothing behind -------------------------------------------------------
@pytest.mark.parametrize("args", [
    ("", "a", "answer", None),
    ("   ", "a", "answer", None),
    ("q", "", "answer", None),
    ("q", "a", "draft", None),
    ("q", "a", None, None),
    ("q", "a", "answer", [{"source": "x"}]),
    ("q", "a", "answer", [{"source": 1, "text": "t"}]),
    ("q", "a", "answer", ["not a dict"]),
    (None, "a", "answer", None),
])
def test_invalid_input_leaves_no_empty_conversation(db, args):
    cs.init_db()
    with pytest.raises(ValueError):
        cs.start_conversation(*args)
    assert table_counts(db) == (0, 0)


def test_append_to_missing_conversation_writes_nothing(db):
    cs.init_db()
    with pytest.raises(cs.ConversationNotFound):
        cs.append_turn(str(uuid.uuid4()), "q", "a", "answer")
    assert table_counts(db) == (0, 0)


# --- transaction rollback -----------------------------------------------------------------------
BOOM = ("CREATE TRIGGER boom BEFORE INSERT ON messages "
        "WHEN NEW.role = 'assistant' AND NEW.content = 'BOOM' "
        "BEGIN SELECT RAISE(ABORT, 'second insert failed'); END")


def add_boom_trigger(path):
    with closing(raw(path)) as conn:
        conn.execute(BOOM)
        conn.commit()


def test_failed_second_insert_rolls_back_a_new_conversation(db):
    cs.init_db()
    add_boom_trigger(db)
    with pytest.raises(sqlite3.DatabaseError, match="second insert failed"):
        cs.start_conversation("q", "BOOM", "answer")
    # Neither message nor the conversation row survives.
    assert table_counts(db) == (0, 0)


def test_failed_second_insert_rolls_back_the_user_message(db):
    cid = cs.start_conversation("q1", "a1", "answer")
    before = cs.get_conversation(cid)
    add_boom_trigger(db)
    with pytest.raises(sqlite3.DatabaseError):
        cs.append_turn(cid, "q2", "BOOM", "answer")
    after = cs.get_conversation(cid)
    assert after == before                       # incl. updated_at
    assert cs.count_messages(cid) == 2


def test_rollback_via_python_failure_between_the_two_inserts(db, monkeypatch):
    cs.init_db()
    real_insert = cs._insert_message
    calls = []

    def flaky(conn, conversation_id, role, *rest):
        calls.append(role)
        if role == "assistant":
            raise RuntimeError("disk on fire")
        return real_insert(conn, conversation_id, role, *rest)

    monkeypatch.setattr(cs, "_insert_message", flaky)
    with pytest.raises(RuntimeError):
        cs.start_conversation("q", "a", "answer")
    assert calls == ["user", "assistant"]
    assert table_counts(db) == (0, 0)
    monkeypatch.setattr(cs, "_insert_message", real_insert)
    cid = cs.start_conversation("q", "a", "answer")   # no lock/transaction leaked
    assert cs.count_messages(cid) == 2


def test_failed_turn_does_not_consume_message_ids_in_a_way_that_breaks_order(db):
    cid = cs.start_conversation("q1", "a1", "answer")
    add_boom_trigger(db)
    with pytest.raises(sqlite3.DatabaseError):
        cs.append_turn(cid, "qx", "BOOM", "answer")
    cs.append_turn(cid, "q2", "a2", "answer")
    ids = [m["id"] for m in cs.get_conversation(cid)["messages"]]
    assert ids == sorted(ids) and len(set(ids)) == 4


# --- independent connections / concurrency ------------------------------------------------------------
def test_threads_with_their_own_connections_write_without_corruption(db):
    cid = cs.start_conversation("q-start", "a-start", "answer")
    workers, turns = 8, 6
    barrier = threading.Barrier(workers)

    def work(w):
        barrier.wait()
        for t in range(turns):
            cs.append_turn(cid, f"q-{w}-{t}", f"a-{w}-{t}", "answer")

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(work, range(workers)))

    msgs = cs.get_conversation(cid)["messages"]
    assert len(msgs) == 2 + workers * turns * 2
    ids = [m["id"] for m in msgs]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    # Each turn stayed adjacent: user then its own assistant reply.
    for user, assistant in zip(msgs[0::2], msgs[1::2]):
        assert user["role"] == "user" and assistant["role"] == "assistant"
        assert user["content"].replace("q-", "") == assistant["content"].replace("a-", "")
    assert rows(db, "PRAGMA integrity_check") == [("ok",)]


def test_threads_creating_conversations_get_distinct_ids(db):
    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(
            lambda i: cs.start_conversation(f"q{i}", f"a{i}", "answer"),
            range(24)))
    assert len(set(ids)) == 24
    assert table_counts(db) == (24, 48)


def test_second_connection_sees_committed_data_and_readers_do_not_block(db):
    cid = cs.start_conversation("q", "a", "answer")
    holder = raw(db)
    holder.isolation_level = None
    holder.execute("BEGIN IMMEDIATE")                # a writer is mid-transaction
    try:
        # WAL: reads still work while another connection holds the write lock.
        assert cs.count_messages(cid) == 2
        assert [m["content"] for m in cs.get_recent_messages(cid, 5)] == ["q", "a"]
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_write_blocked_by_another_writer_fails_cleanly_and_writes_nothing(
        db, monkeypatch):
    cid = cs.start_conversation("q", "a", "answer")
    monkeypatch.setattr(cs, "BUSY_TIMEOUT_SECONDS", 0.2)
    holder = raw(db)
    holder.isolation_level = None
    holder.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            cs.append_turn(cid, "q2", "a2", "answer")
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert cs.count_messages(cid) == 2
    cs.append_turn(cid, "q2", "a2", "answer")        # works once the lock is gone
    assert cs.count_messages(cid) == 4


# --- path configuration ------------------------------------------------------------------------------
@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_env_value_falls_back_to_default(monkeypatch, blank):
    monkeypatch.setenv(cs.DB_PATH_ENV, blank)
    assert cs.get_db_path() == cs.default_db_path()


def test_env_var_overrides_path(monkeypatch, tmp_path):
    target = tmp_path / "custom.sqlite3"
    monkeypatch.setenv(cs.DB_PATH_ENV, str(target))
    assert cs.get_db_path() == target.resolve()


def test_relative_env_path_resolves_against_backend_not_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(cs.DB_PATH_ENV, "some/where/c.sqlite3")
    path = cs.get_db_path()
    assert path == (Path(conftest.BACKEND_DIR) / "some/where/c.sqlite3").resolve()
    assert tmp_path not in path.parents                # computed only, never created


def test_parent_directories_are_created_on_first_use(db):
    assert not db.parent.exists()
    cs.start_conversation("q", "a", "answer")
    assert db.is_file()


def test_database_recreated_if_file_deleted_while_running(db):
    cs.start_conversation("q", "a", "answer")
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    cid = cs.start_conversation("q2", "a2", "answer")  # must not hit "no such table"
    assert cs.count_messages(cid) == 2


# --- isolation from the real development database ------------------------------------------------------------
def test_suite_is_pointed_at_a_temp_database_by_conftest():
    # `db` fixture not used: this is the environment every other test starts in.
    assert os.environ[cs.DB_PATH_ENV] == conftest.TEST_CONVERSATION_DB
    assert cs.get_db_path() == Path(conftest.TEST_CONVERSATION_DB).resolve()
    real = Path(conftest.REAL_CONVERSATION_DB).resolve()
    assert cs.get_db_path() != real
    assert real not in cs.get_db_path().parents


def test_using_the_store_never_touches_the_real_database_files():
    cid = cs.start_conversation("isolation", "probe", "answer")
    cs.delete_conversation(cid)
    assert conftest.snapshot_files(conftest.REAL_CONVERSATION_FILES) == \
        conftest.REAL_CONVERSATION_BASELINE


def test_real_database_files_are_gitignored():
    import subprocess
    root = Path(conftest.BACKEND_DIR).parent
    for name in ("conversations.sqlite3", "conversations.sqlite3-wal",
                 "conversations.sqlite3-shm", "conversations.sqlite3-journal"):
        out = subprocess.run(
            ["git", "check-ignore", f"backend/database/{name}"],
            cwd=root, capture_output=True, text=True)
        assert out.returncode == 0, f"{name} is not ignored by git"


# --- NUL validation -------------------------------------------------------------------
@pytest.mark.parametrize("question,answer", [
    ("\x00leading", "a"),
    ("mid\x00dle", "a"),
    ("trailing\x00", "a"),
    ("\x00", "a"),
    ("q", "\x00leading"),
    ("q", "mid\x00dle"),
    ("q", "trailing\x00"),
])
def test_nul_characters_are_rejected_with_value_error(db, question, answer):
    cs.init_db()
    with pytest.raises(ValueError, match="NUL"):
        cs.start_conversation(question, answer, "answer")
    assert table_counts(db) == (0, 0)
    cid = cs.start_conversation("ok", "ok", "answer")
    with pytest.raises(ValueError, match="NUL"):
        cs.append_turn(cid, question, answer, "answer")
    assert cs.count_messages(cid) == 2


def test_nul_rejection_is_not_left_to_the_sql_check(db):
    # An embedded NUL passes SQLite's length() > 0, so Python must catch it.
    cs.init_db()
    with closing(raw(db)) as conn:
        conn.execute("INSERT INTO conversations VALUES ('c','t','t')")
        conn.execute("INSERT INTO messages (conversation_id, role, content, "
                     "created_at) VALUES ('c', 'user', 'a' || char(0) || 'b', 't')")
        conn.commit()
    with pytest.raises(ValueError):
        cs.start_conversation("a\x00b", "x", "answer")


def test_citation_text_with_nul_round_trips_through_json(db):
    # PDF text can contain NULs; JSON escapes them, so citations are kept as-is.
    src = [{"source": "a.pdf", "text": "x\x00y"}]
    cid = cs.start_conversation("q", "a", "answer", src)
    assert cs.get_conversation(cid)["messages"][1]["sources"] == src


# --- schema version protection -----------------------------------------------------------
def make_db_with_version(path, version, journal="delete"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(path))) as conn:
        conn.execute(f"PRAGMA journal_mode = {journal}")
        conn.execute("CREATE TABLE future_table (x)")
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()


def fingerprint(path):
    return (Path(path).read_bytes(),
            sorted(p.name for p in Path(path).parent.iterdir()))


def test_newer_schema_version_is_refused_and_left_untouched(db):
    make_db_with_version(db, 7)
    before = fingerprint(db)
    with pytest.raises(cs.UnsupportedSchemaVersion, match="version 7"):
        cs.init_db()
    assert rows(db, "PRAGMA user_version") == [(7,)]            # not reset to 1
    assert rows(db, "PRAGMA journal_mode") == [("delete",)]     # not switched to WAL
    assert {r[0] for r in rows(db, "SELECT name FROM sqlite_master")} == \
        {"future_table"}                                         # no tables added
    assert fingerprint(db) == before                             # byte-identical


def test_every_public_call_refuses_a_newer_database(db):
    make_db_with_version(db, 7)
    cid = str(uuid.uuid4())
    for call in (
        lambda: cs.start_conversation("q", "a", "answer"),
        lambda: cs.append_turn(cid, "q", "a", "answer"),
        lambda: cs.get_conversation(cid),
        lambda: cs.get_recent_messages(cid, 3),
        lambda: cs.count_messages(cid),
        lambda: cs.delete_conversation(cid),
        lambda: cs.conversation_exists(cid),
    ):
        with pytest.raises(cs.UnsupportedSchemaVersion):
            call()
    assert rows(db, "PRAGMA user_version") == [(7,)]


def test_unsupported_version_is_never_recorded_as_initialized(db):
    make_db_with_version(db, 2)
    with pytest.raises(cs.UnsupportedSchemaVersion):
        cs.init_db()
    assert str(db) not in cs._initialized
    with pytest.raises(cs.UnsupportedSchemaVersion):
        cs.start_conversation("q", "a", "answer")        # checked again, not cached


def test_error_message_is_explicit(db):
    make_db_with_version(db, 9)
    with pytest.raises(cs.UnsupportedSchemaVersion) as info:
        cs.init_db()
    text = str(info.value)
    assert "9" in text and str(cs.SCHEMA_VERSION) in text
    assert "Refusing to modify" in text and cs.DB_PATH_ENV in text


def test_supported_versions_still_initialize_normally(db):
    cid = cs.start_conversation("q", "a", "answer")
    assert rows(db, "PRAGMA user_version") == [(cs.SCHEMA_VERSION,)]
    cs._initialized.clear()
    cs.init_db()
    cs.init_db()
    assert cs.count_messages(cid) == 2                  # re-init keeps the data
    assert rows(db, "PRAGMA user_version") == [(cs.SCHEMA_VERSION,)]


def test_unversioned_database_gets_the_schema_and_a_version(db):
    make_db_with_version(db, 0)                         # version 0: not initialized
    cid = cs.start_conversation("q", "a", "answer")
    assert rows(db, "PRAGMA user_version") == [(cs.SCHEMA_VERSION,)]
    assert rows(db, "PRAGMA journal_mode") == [("wal",)]
    assert cs.count_messages(cid) == 2


# --- retry policy and failed initialization ------------------------------------------------
def locked():
    return sqlite3.OperationalError("database is locked")


def test_retry_busy_retries_then_succeeds(monkeypatch):
    sleeps = []
    monkeypatch.setattr(cs, "_sleep", sleeps.append)
    outcomes = [locked(), locked(), "done"]

    def op():
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    assert cs._retry_busy(op) == "done"
    assert len(sleeps) == 2
    assert all(0 < s <= cs.INIT_RETRY_MAX_DELAY * 1.5 for s in sleeps)


def test_retry_busy_is_bounded(monkeypatch):
    monkeypatch.setattr(cs, "_sleep", lambda s: None)
    monkeypatch.setattr(cs, "INIT_RETRY_SECONDS", 0.05)
    calls = []

    def always_locked():
        calls.append(1)
        time.sleep(0.01)
        raise locked()

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        cs._retry_busy(always_locked)
    assert 2 <= len(calls) < 50                     # retried, but not forever


@pytest.mark.parametrize("error", [
    sqlite3.OperationalError("no such table: x"),
    sqlite3.OperationalError("unable to open database file"),
    sqlite3.IntegrityError("constraint failed"),
    RuntimeError("boom"),
])
def test_retry_busy_does_not_retry_other_errors(monkeypatch, error):
    monkeypatch.setattr(cs, "_sleep", lambda s: None)
    calls = []

    def op():
        calls.append(1)
        raise error

    with pytest.raises(type(error)):
        cs._retry_busy(op)
    assert len(calls) == 1


def test_failed_initialization_is_not_recorded_and_is_retried_next_time(
        db, monkeypatch):
    real = cs._initialize_database

    def broken(path):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(cs, "_initialize_database", broken)
    with pytest.raises(RuntimeError):
        cs.init_db()
    with pytest.raises(RuntimeError):
        cs.start_conversation("q", "a", "answer")
    assert str(db) not in cs._initialized

    monkeypatch.setattr(cs, "_initialize_database", real)
    cid = cs.start_conversation("q", "a", "answer")        # recovers
    assert str(db) in cs._initialized
    assert cs.count_messages(cid) == 2


def test_schema_creation_is_all_or_nothing(db, monkeypatch):
    statements = list(cs._SCHEMA_STATEMENTS)
    statements[1] = "CREATE TABLE this is not valid sql"
    monkeypatch.setattr(cs, "_SCHEMA_STATEMENTS", tuple(statements))
    with pytest.raises(sqlite3.OperationalError):
        cs.init_db()
    assert rows(db, "SELECT name FROM sqlite_master") == []   # first table rolled back
    assert rows(db, "PRAGMA user_version") == [(0,)]
    assert str(db) not in cs._initialized


# --- consistent snapshot ------------------------------------------------------------------------
class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class HookedConnection:
    """Proxy that runs `hook` right after the conversation row has been read."""

    def __init__(self, conn, hook):
        self._conn, self._hook, self._fired = conn, hook, False

    def execute(self, sql, *args):
        result = self._conn.execute(sql, *args)
        if not self._fired and "FROM conversations" in sql:
            self._fired = True
            fetched = result.fetchall()          # the first read has happened...
            self._hook()                         # ...now another connection writes
            return _Rows(fetched)
        return result

    def __getattr__(self, name):
        return getattr(self._conn, name)


def hook_between_reads(monkeypatch, hook):
    real_open = cs._open
    monkeypatch.setattr(cs, "_open", lambda path: HookedConnection(
        real_open(path), hook))
    return real_open


def test_get_conversation_is_one_snapshot_when_a_turn_is_saved_midway(
        db, monkeypatch):
    cid = cs.start_conversation("q1", "a1", "answer")
    original = cs.get_conversation(cid)

    def writer():
        with closing(sqlite3.connect(str(db), timeout=5)) as other:
            other.execute("PRAGMA foreign_keys = ON")
            other.execute("BEGIN IMMEDIATE")
            other.execute("INSERT INTO messages (conversation_id, role, content,"
                          " created_at) VALUES (?, 'user', 'q2', 't')", (cid,))
            other.execute("INSERT INTO messages (conversation_id, role, content,"
                          " kind, created_at) VALUES (?, 'assistant', 'a2',"
                          " 'answer', 't')", (cid,))
            other.execute("UPDATE conversations SET updated_at = 'later' "
                          "WHERE id = ?", (cid,))
            other.execute("COMMIT")

    real_open = hook_between_reads(monkeypatch, writer)
    snapshot = cs.get_conversation(cid)
    monkeypatch.setattr(cs, "_open", real_open)

    # The row and its messages come from the same moment: both "before" the turn.
    assert snapshot["updated_at"] == original["updated_at"]
    assert [m["content"] for m in snapshot["messages"]] == ["q1", "a1"]
    # The write did commit; a later read sees it.
    assert [m["content"] for m in cs.get_conversation(cid)["messages"]] == \
        ["q1", "a1", "q2", "a2"]


def test_get_conversation_is_one_snapshot_when_deleted_midway(db, monkeypatch):
    cid = cs.start_conversation("q1", "a1", "answer")

    def deleter():
        with closing(sqlite3.connect(str(db), timeout=5)) as other:
            other.execute("PRAGMA foreign_keys = ON")
            other.execute("DELETE FROM conversations WHERE id = ?", (cid,))
            other.commit()

    real_open = hook_between_reads(monkeypatch, deleter)
    snapshot = cs.get_conversation(cid)
    monkeypatch.setattr(cs, "_open", real_open)

    # Without a snapshot this would be a conversation with zero messages.
    assert snapshot is not None
    assert [m["content"] for m in snapshot["messages"]] == ["q1", "a1"]
    assert cs.get_conversation(cid) is None


def test_get_conversation_leaves_no_open_transaction(db):
    cid = cs.start_conversation("q", "a", "answer")
    cs.get_conversation(cid)
    cs.get_conversation(str(uuid.uuid4()))                # early-return path
    cs.append_turn(cid, "q2", "a2", "answer")             # would block if leaked
    assert cs.count_messages(cid) == 4


# --- simultaneous first-time initialization ------------------------------------------------------
def assert_schema_is_valid_and_usable(db):
    objects = rows(db, "SELECT type, name FROM sqlite_master "
                       "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")
    assert objects == [("index", "idx_messages_conversation"),
                       ("table", "conversations"), ("table", "messages")]
    assert rows(db, "PRAGMA user_version") == [(cs.SCHEMA_VERSION,)]
    assert rows(db, "PRAGMA journal_mode") == [("wal",)]
    assert rows(db, "PRAGMA integrity_check") == [("ok",)]
    assert rows(db, "PRAGMA foreign_key_check") == []
    before = table_counts(db)
    cid = cs.start_conversation("after", "ok", "answer")      # normal writes work
    cs.append_turn(cid, "after2", "ok2", "answer")
    assert cs.count_messages(cid) == 4
    assert table_counts(db) == (before[0] + 1, before[1] + 4)


def run_simultaneously(workers, target):
    """Hold every worker at a barrier, then release them all at once."""
    barrier = threading.Barrier(workers, timeout=30)
    results, errors = [], []

    def run(i):
        try:
            barrier.wait()                     # genuinely simultaneous start
            results.append(target(i))
        except BaseException as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    return results, errors


def init_and_write(i):
    cs.init_db()
    return cs.start_conversation(f"q{i}", f"a{i}", "answer")


@pytest.mark.parametrize("trial", range(6))
def test_threads_initialize_one_fresh_database_simultaneously(db, trial):
    workers = 16
    cs._initialized.clear()
    results, errors = run_simultaneously(workers, init_and_write)
    assert errors == []                                   # no "database is locked"
    assert len(results) == workers and len(set(results)) == workers
    assert table_counts(db) == (workers, workers * 2)
    assert_schema_is_valid_and_usable(db)


@pytest.mark.parametrize("trial", range(6))
def test_sqlite_level_init_is_safe_without_the_in_process_lock(db, trial):
    """Bypasses _init_lock: this is what separate worker processes face."""
    results, errors = run_simultaneously(
        16, lambda i: cs._initialize_database(db))
    assert errors == []
    assert_schema_is_valid_and_usable(db)


def test_the_unprotected_sequence_really_fails_here(db):
    """Keeps the tests above honest: they must be able to see the race."""
    db.parent.mkdir(parents=True, exist_ok=True)

    def unprotected(_):
        with closing(cs._open(db)) as conn:
            conn.execute("PRAGMA journal_mode = WAL")      # no retry, no lock

    failures = 0
    for _ in range(10):
        for leftover in db.parent.iterdir():
            leftover.unlink()
        _, errors = run_simultaneously(16, unprotected)
        failures += len(errors)
    assert failures > 0, "could not reproduce the lock race; the test is not sharp"


def test_processes_initialize_one_fresh_database_simultaneously(tmp_path):
    from concurrency_worker import run

    workers, trials = 8, 3
    # spawn = fresh interpreters, exactly like separate uvicorn workers.
    ctx = multiprocessing.get_context("spawn")

    for trial in range(trials):
        path = tmp_path / f"proc-{trial}" / "conversations.sqlite3"
        barrier, results = ctx.Barrier(workers), ctx.Queue()
        procs = [ctx.Process(target=run, args=(str(path), barrier, results))
                 for _ in range(workers)]
        [p.start() for p in procs]
        outcomes = [results.get(timeout=120) for _ in procs]
        [p.join(30) for p in procs]

        assert [o for o in outcomes if o[0] != "ok"] == []   # no lock errors
        assert all(p.exitcode == 0 for p in procs)
        assert len({o[1] for o in outcomes}) == workers
        assert rows(path, "SELECT COUNT(*) FROM conversations") == [(workers,)]
        assert rows(path, "SELECT COUNT(*) FROM messages") == [(workers * 2,)]
        assert [r[0] for r in rows(
            path, "SELECT name FROM sqlite_master "
                  "WHERE name NOT LIKE 'sqlite_%' ORDER BY name")] == [
            "conversations", "idx_messages_conversation", "messages"]
        assert rows(path, "PRAGMA user_version") == [(cs.SCHEMA_VERSION,)]
        assert rows(path, "PRAGMA journal_mode") == [("wal",)]
        assert rows(path, "PRAGMA integrity_check") == [("ok",)]


# --- default location per platform (pure function: no real environment used) -----------------
HOME_WIN = Path("C:/Users/dev")
HOME_POSIX = Path("/home/dev")
APP = "enterprise-knowledge-assistant"


def test_windows_default_uses_localappdata():
    got = cs.default_db_path("win32", {"LOCALAPPDATA": "C:/Data/Local"}, HOME_WIN)
    assert got == Path("C:/Data/Local") / APP / "conversations.sqlite3"


@pytest.mark.parametrize("env", [{}, {"LOCALAPPDATA": ""}, {"LOCALAPPDATA": "  "}])
def test_windows_falls_back_to_home_appdata_local(env):
    got = cs.default_db_path("win32", env, HOME_WIN)
    assert got == HOME_WIN / "AppData" / "Local" / APP / "conversations.sqlite3"


def test_macos_default_uses_application_support():
    got = cs.default_db_path("darwin", {"XDG_DATA_HOME": "/ignored"}, HOME_POSIX)
    assert got == HOME_POSIX / "Library" / "Application Support" / APP / \
        "conversations.sqlite3"


def test_linux_default_uses_xdg_data_home():
    got = cs.default_db_path("linux", {"XDG_DATA_HOME": "/srv/xdg"}, HOME_POSIX)
    assert got == Path("/srv/xdg") / APP / "conversations.sqlite3"


@pytest.mark.parametrize("env", [
    {}, {"XDG_DATA_HOME": ""}, {"XDG_DATA_HOME": "  "},
    {"XDG_DATA_HOME": "relative/dir"},        # XDG: relative values are ignored
])
def test_linux_falls_back_to_local_share(env):
    got = cs.default_db_path("linux", env, HOME_POSIX)
    assert got == HOME_POSIX / ".local" / "share" / APP / "conversations.sqlite3"


def test_other_unix_platforms_follow_the_linux_rule():
    got = cs.default_db_path("freebsd13", {}, HOME_POSIX)
    assert got == HOME_POSIX / ".local" / "share" / APP / "conversations.sqlite3"


def test_default_path_never_depends_on_cwd_or_the_repository(monkeypatch, tmp_path):
    monkeypatch.delenv(cs.DB_PATH_ENV, raising=False)
    first = cs.get_db_path()
    monkeypatch.chdir(tmp_path)
    assert cs.get_db_path() == first == cs.default_db_path()
    assert first.is_absolute() and first.name == "conversations.sqlite3"
    assert Path(conftest.BACKEND_DIR) not in first.parents     # outside the repo
    assert not cs.looks_onedrive_synced(first)                 # and unsynchronised


def test_env_var_has_priority_over_the_platform_default(monkeypatch, tmp_path):
    target = tmp_path / "chosen.sqlite3"
    monkeypatch.setenv(cs.DB_PATH_ENV, str(target))
    assert cs.get_db_path() == target.resolve() != cs.default_db_path()


def test_default_location_is_created_on_first_use(monkeypatch, tmp_path):
    """The real default path, redirected into tmp_path via the platform vars."""
    monkeypatch.delenv(cs.DB_PATH_ENV, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    expected = cs.default_db_path()
    assert tmp_path in expected.parents                       # nothing real touched
    assert not expected.parent.exists()
    cid = cs.start_conversation("q", "a", "answer")
    assert expected.is_file() and cs.count_messages(cid) == 2


# --- OneDrive warning ----------------------------------------------------------------------------
@pytest.mark.parametrize("path,synced", [
    (r"C:\Users\dev\OneDrive\Documents\x.sqlite3", True),
    (r"C:\Users\dev\OneDrive - Contoso\x.sqlite3", True),
    (r"C:\Users\dev\onedrive\x.sqlite3", True),
    (r"C:\Users\dev\AppData\Local\app\x.sqlite3", False),
    (r"C:\Users\dev\Documents\x.sqlite3", False),
])
def test_onedrive_detection_by_path_component(path, synced):
    assert cs.looks_onedrive_synced(path, environ={}) is synced


def test_onedrive_detection_by_environment_root(tmp_path):
    root = tmp_path / "Cloud"
    inside = root / "deep" / "x.sqlite3"
    assert cs.looks_onedrive_synced(inside, {"OneDriveCommercial": str(root)})
    assert cs.looks_onedrive_synced(inside, {"OneDrive": str(root)})
    assert not cs.looks_onedrive_synced(inside, {})
    assert not cs.looks_onedrive_synced(tmp_path / "other.sqlite3",
                                        {"OneDrive": str(root)})


def test_warning_logged_for_a_configured_path_inside_onedrive(
        monkeypatch, tmp_path, caplog):
    synced = tmp_path / "OneDrive" / "sub" / "c.sqlite3"
    monkeypatch.setenv(cs.DB_PATH_ENV, str(synced))
    with caplog.at_level("WARNING", logger=cs.logger.name):
        cs.init_db()
    messages = [r.getMessage() for r in caplog.records]
    assert any("OneDrive" in m and str(synced) in m and cs.DB_PATH_ENV in m
               for m in messages)
    assert synced.is_file()                      # warned, but still works


def test_no_warning_for_an_unsynchronised_path(db, caplog):
    with caplog.at_level("WARNING", logger=cs.logger.name):
        cs.init_db()
    assert not [r for r in caplog.records if "OneDrive" in r.getMessage()]


# --- WAL is mandatory ------------------------------------------------------------------------------------
class WalRefusingConnection:
    """Behaves like SQLite on a filesystem that cannot do WAL."""

    def __init__(self, conn, statements):
        self._conn, self._statements = conn, statements

    def execute(self, sql, *args):
        self._statements.append(sql.strip())
        if sql.strip().upper().replace("  ", " ") == "PRAGMA JOURNAL_MODE = WAL":
            class Refused:
                def fetchone(self):
                    return ("delete",)
            return Refused()
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


@pytest.fixture()
def wal_refused(monkeypatch):
    statements = []
    real_open = cs._open
    monkeypatch.setattr(cs, "_open", lambda p: WalRefusingConnection(
        real_open(p), statements))
    return real_open, statements


def test_wal_refusal_raises_a_descriptive_error(db, wal_refused):
    with pytest.raises(cs.WalUnavailable) as info:
        cs.init_db()
    text = str(info.value)
    assert str(db) in text                       # names the database
    assert "WAL" in text and "'delete'" in text  # what happened
    assert "network" in text and "synchronised" in text and "OneDrive" in text
    assert cs.DB_PATH_ENV in text                # how to fix it


def test_wal_refusal_creates_nothing_and_is_not_recorded(db, wal_refused):
    with pytest.raises(cs.WalUnavailable):
        cs.init_db()
    assert str(db) not in cs._initialized
    assert rows(db, "SELECT name FROM sqlite_master") == []     # no schema
    assert rows(db, "PRAGMA user_version") == [(0,)]
    assert rows(db, "PRAGMA journal_mode") == [("delete",)]


def test_every_public_call_fails_when_wal_is_refused(db, wal_refused):
    cid = str(uuid.uuid4())
    for call in (
        lambda: cs.start_conversation("q", "a", "answer"),
        lambda: cs.append_turn(cid, "q", "a", "answer"),
        lambda: cs.get_conversation(cid),
        lambda: cs.get_recent_messages(cid, 3),
        lambda: cs.count_messages(cid),
        lambda: cs.delete_conversation(cid),
    ):
        with pytest.raises(cs.WalUnavailable):
            call()
    assert str(db) not in cs._initialized          # never silently "initialized"


def test_wal_refusal_is_not_retried_as_if_it_were_a_lock(db, wal_refused, monkeypatch):
    _, statements = wal_refused
    monkeypatch.setattr(cs, "_sleep", lambda s: pytest.fail("retried a WAL refusal"))
    with pytest.raises(cs.WalUnavailable):
        cs.init_db()
    assert [s for s in statements if "= WAL" in s.upper()] == [
        "PRAGMA journal_mode = WAL"]               # attempted exactly once


def test_there_is_no_non_wal_opt_out(db, wal_refused, monkeypatch):
    for name in ("CONVERSATION_DB_ALLOW_NON_WAL", "ALLOW_NON_WAL",
                 "CONVERSATION_DB_JOURNAL_MODE"):
        monkeypatch.setenv(name, "1")
    with pytest.raises(cs.WalUnavailable):
        cs.init_db()


def test_initialization_recovers_once_wal_works_again(db, wal_refused, monkeypatch):
    real_open, _ = wal_refused
    with pytest.raises(cs.WalUnavailable):
        cs.init_db()
    with pytest.raises(cs.WalUnavailable):
        cs.start_conversation("q", "a", "answer")
    monkeypatch.setattr(cs, "_open", real_open)               # filesystem "fixed"
    cid = cs.start_conversation("q", "a", "answer")
    assert str(db) in cs._initialized
    assert cs.count_messages(cid) == 2
    assert rows(db, "PRAGMA journal_mode") == [("wal",)]
    assert rows(db, "PRAGMA user_version") == [(cs.SCHEMA_VERSION,)]


def test_busy_retry_still_works_while_enabling_wal(db, monkeypatch):
    """A transient lock on the WAL switch is retried; WAL then succeeds."""
    real_open = cs._open
    state = {"busy_left": 3, "attempts": 0}

    class Flaky:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if sql.strip().upper() == "PRAGMA JOURNAL_MODE = WAL":
                state["attempts"] += 1
                if state["busy_left"] > 0:
                    state["busy_left"] -= 1
                    raise sqlite3.OperationalError("database is locked")
            return self._conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    sleeps = []
    monkeypatch.setattr(cs, "_sleep", sleeps.append)
    monkeypatch.setattr(cs, "_open", lambda p: Flaky(real_open(p)))
    cs.init_db()
    assert state["attempts"] == 4 and len(sleeps) == 3
    monkeypatch.setattr(cs, "_open", real_open)
    assert rows(db, "PRAGMA journal_mode") == [("wal",)]
    assert str(db) in cs._initialized


def test_busy_retry_is_still_bounded_while_enabling_wal(db, monkeypatch):
    real_open = cs._open

    class AlwaysBusy:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if sql.strip().upper() == "PRAGMA JOURNAL_MODE = WAL":
                time.sleep(0.01)
                raise sqlite3.OperationalError("database is locked")
            return self._conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(cs, "_sleep", lambda s: None)
    monkeypatch.setattr(cs, "INIT_RETRY_SECONDS", 0.1)
    monkeypatch.setattr(cs, "_open", lambda p: AlwaysBusy(real_open(p)))
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        cs.init_db()
    assert str(db) not in cs._initialized


# --- the real-database guard itself ------------------------------------------------------------
SIDECARS = ("", "-wal", "-shm", "-journal")


def test_guard_covers_default_legacy_path_and_all_sidecars():
    import os
    guarded = set(conftest.REAL_CONVERSATION_FILES)
    default = os.path.normcase(os.path.abspath(str(cs.default_db_path())))
    legacy = os.path.normcase(os.path.abspath(
        os.path.join(conftest.BACKEND_DIR, "database", "conversations.sqlite3")))
    for base in (default, legacy):
        for suffix in SIDECARS:
            assert base + suffix in guarded
    # The temp database used by the suite is, of course, not guarded.
    assert not any(f.startswith(os.path.normcase(conftest.SESSION_CONVERSATION_DIR))
                   for f in guarded)


def test_guard_also_covers_a_database_configured_in_the_developers_shell(tmp_path):
    """conftest runs in a subprocess with CONVERSATION_DB_PATH preset, as a
    developer's shell might have it, and must both guard it and override it."""
    import os
    import subprocess
    import sys

    mine = tmp_path / "my-real-db.sqlite3"
    code = (
        "import sys, os, json; sys.path.insert(0, 'tests'); import conftest; "
        "print(json.dumps({'guarded': conftest.REAL_CONVERSATION_FILES, "
        "'in_use': os.environ['CONVERSATION_DB_PATH']}))"
    )
    env = dict(os.environ, CONVERSATION_DB_PATH=str(mine))
    out = subprocess.run([sys.executable, "-I", "-c",
                          "import sys; sys.path.insert(0, r'%s'); %s" % (
                              conftest.BACKEND_DIR, code)],
                         cwd=conftest.BACKEND_DIR, env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-500:]
    info = json.loads(out.stdout.strip().splitlines()[-1])
    base = os.path.normcase(os.path.abspath(str(mine)))
    for suffix in SIDECARS:
        assert base + suffix in info["guarded"]
    assert info["in_use"] != str(mine)                 # overridden for the run
    assert not mine.exists()                           # and never created
