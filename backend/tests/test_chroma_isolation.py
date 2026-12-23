"""The suite must never open or modify the real development ChromaDB."""
import importlib
import os
import sys

import conftest
from conftest import (
    BACKEND_DIR, OPENED_CHROMA_PATHS, REAL_DB_BASELINE, REAL_DB_DIR,
    SESSION_CHROMA_DIR, snapshot_dir,
)


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return os.path.commonpath([path, root]) == root


def _fresh_import(monkeypatch, *names):
    # monkeypatch restores sys.modules afterwards, so other tests are unaffected.
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    return [importlib.import_module(name) for name in names]


def test_relative_dev_path_is_redirected_to_a_temp_dir(monkeypatch):
    import chromadb
    monkeypatch.chdir(BACKEND_DIR)          # exactly how the app resolves it
    client = chromadb.PersistentClient(path="database/chroma_db")
    client.get_or_create_collection("isolation_probe").add(
        ids=["1"], documents=["x"], embeddings=[[0.0, 1.0]])
    used = OPENED_CHROMA_PATHS[-1]
    assert _inside(used, SESSION_CHROMA_DIR)
    assert not _inside(used, REAL_DB_DIR)
    assert snapshot_dir(REAL_DB_DIR) == REAL_DB_BASELINE


def test_absolute_real_db_path_is_also_redirected():
    import chromadb
    chromadb.PersistentClient(path=REAL_DB_DIR)
    assert not _inside(OPENED_CHROMA_PATHS[-1], REAL_DB_DIR)
    assert snapshot_dir(REAL_DB_DIR) == REAL_DB_BASELINE


def test_importing_repo_modules_cannot_reach_the_real_db(monkeypatch):
    monkeypatch.chdir(BACKEND_DIR)
    before = len(OPENED_CHROMA_PATHS)
    _fresh_import(monkeypatch, "rag.vector_store", "rag.retriever",
                  "services.rag_service")
    opened = OPENED_CHROMA_PATHS[before:]
    assert opened, "importing rag.vector_store should open a client"
    assert all(not _inside(p, REAL_DB_DIR) for p in opened)
    assert all(_inside(p, SESSION_CHROMA_DIR) for p in opened)
    assert snapshot_dir(REAL_DB_DIR) == REAL_DB_BASELINE


def test_no_client_in_this_session_has_touched_the_real_db():
    assert OPENED_CHROMA_PATHS, "conftest wrapper is not active"
    assert all(not _inside(p, REAL_DB_DIR) for p in OPENED_CHROMA_PATHS)
    assert snapshot_dir(REAL_DB_DIR) == REAL_DB_BASELINE


def test_session_guard_is_registered():
    assert callable(conftest.pytest_sessionfinish)


def test_snapshot_detects_modification_and_creation(tmp_path):
    """Sanity check that the guard would notice a change."""
    assert snapshot_dir(str(tmp_path / "missing")) is None
    db = tmp_path / "db"
    db.mkdir()
    (db / "chroma.sqlite3").write_bytes(b"one")
    first = snapshot_dir(str(db))
    (db / "chroma.sqlite3").write_bytes(b"two")
    second = snapshot_dir(str(db))
    (db / "extra.bin").write_bytes(b"x")
    third = snapshot_dir(str(db))
    assert first != second != third and first != third
