"""Shared test setup: no real embedding model, no live Gemini."""
import os
import sys
import types

import pytest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)
if not os.environ.get("GEMINI_API_KEY", "").strip():
    os.environ["GEMINI_API_KEY"] = "test-key"

# --- ChromaDB isolation ------------------------------------------------------
# rag.vector_store opens PersistentClient("database/chroma_db") at import time,
# relative to the working directory, which would be the real development DB.
# This runs when conftest is imported, before any test or repo module, so it
# does not depend on collection order. Real Chroma is still used: only the
# location changes. Any path outside the system temp directory (which includes
# pytest's tmp_path) is redirected into a per-session temp directory; paths
# already inside it, such as the integration tests' tmp_path, are left alone.
import atexit
import hashlib
import shutil
import tempfile

import chromadb

REAL_DB_DIR = os.path.join(BACKEND_DIR, "database", "chroma_db")
_TEMP_ROOT = os.path.realpath(tempfile.gettempdir())
SESSION_CHROMA_DIR = tempfile.mkdtemp(prefix="eka-test-chroma-")
atexit.register(shutil.rmtree, SESSION_CHROMA_DIR, ignore_errors=True)
_real_persistent_client = chromadb.PersistentClient


OPENED_CHROMA_PATHS = []  # every location a PersistentClient actually used


def _isolated_persistent_client(path=".", *args, **kwargs):
    resolved = os.path.realpath(os.path.abspath(str(path)))
    if os.path.commonpath([resolved, _TEMP_ROOT]) != _TEMP_ROOT:
        # Redirect, keeping a readable, collision-free name per requested path.
        digest = hashlib.sha1(resolved.encode()).hexdigest()[:12]
        resolved = os.path.join(SESSION_CHROMA_DIR, digest)
    OPENED_CHROMA_PATHS.append(resolved)
    return _real_persistent_client(resolved, *args, **kwargs)


chromadb.PersistentClient = _isolated_persistent_client


def snapshot_dir(root):
    """Content fingerprint of a directory tree: (relpath, size, mtime_ns, sha256)."""
    if not os.path.isdir(root):
        return None
    entries = []
    for folder, _, files in os.walk(root):
        for name in sorted(files):
            full = os.path.join(folder, name)
            info = os.stat(full)
            with open(full, "rb") as handle:
                digest = hashlib.sha256(handle.read()).hexdigest()
            entries.append((os.path.relpath(full, root), info.st_size,
                            info.st_mtime_ns, digest))
    return sorted(entries)


# Taken before any test runs; compared again when the session ends.
REAL_DB_BASELINE = snapshot_dir(REAL_DB_DIR)

# --- Conversation database isolation -----------------------------------------
# Real databases that must never be created, read or changed by the suite:
#   * the platform default (outside the repo, e.g. %LOCALAPPDATA%\...),
#   * the old repo-relative default,
#   * whatever CONVERSATION_DB_PATH the developer's shell had set.
# Their SQLite sidecars are included. The path is resolved *before* the
# override below, then CONVERSATION_DB_PATH is pointed at a temp file before
# any repo module is imported, overriding the developer's shell value.
from database import conversation_store as _store   # stdlib-only module

_configured_in_shell = bool(os.environ.get(_store.DB_PATH_ENV, "").strip())
REAL_CONVERSATION_DB = str(_store.default_db_path())
_real_databases = [
    REAL_CONVERSATION_DB,
    os.path.join(BACKEND_DIR, "database", "conversations.sqlite3"),  # old default
]
if _configured_in_shell:
    _real_databases.append(str(_store.get_db_path()))

REAL_CONVERSATION_FILES = list(dict.fromkeys(
    os.path.normcase(os.path.abspath(db)) + suffix
    for db in _real_databases
    for suffix in ("", "-wal", "-shm", "-journal")
))

SESSION_CONVERSATION_DIR = tempfile.mkdtemp(prefix="eka-test-conversations-")
atexit.register(shutil.rmtree, SESSION_CONVERSATION_DIR, ignore_errors=True)
TEST_CONVERSATION_DB = os.path.join(SESSION_CONVERSATION_DIR, "conversations.sqlite3")
os.environ["CONVERSATION_DB_PATH"] = TEST_CONVERSATION_DB


def snapshot_files(paths):
    """Fingerprint of individual files; absent files are recorded as None."""
    result = {}
    for path in paths:
        if not os.path.exists(path):
            result[path] = None
            continue
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        info = os.stat(path)
        result[path] = (info.st_size, info.st_mtime_ns, digest)
    return result


REAL_CONVERSATION_BASELINE = snapshot_files(REAL_CONVERSATION_FILES)


def pytest_sessionfinish(session, exitstatus):
    if snapshot_dir(REAL_DB_DIR) != REAL_DB_BASELINE:
        print("\nERROR: the suite modified the real development ChromaDB "
              f"at {REAL_DB_DIR}")
        session.exitstatus = 1
    if snapshot_files(REAL_CONVERSATION_FILES) != REAL_CONVERSATION_BASELINE:
        print("\nERROR: the suite created or modified the real conversation "
              f"database (guarded: {REAL_CONVERSATION_FILES[0]} and others)")
        session.exitstatus = 1

# Importing rag.embedding_service loads SentenceTransformer (slow, downloads
# weights). Unit tests never need it, so register a lightweight stand-in.
_stub = types.ModuleType("rag.embedding_service")
_stub.model = types.SimpleNamespace(
    encode=lambda q: types.SimpleNamespace(tolist=lambda: [0.0])
)
_stub.generate_embeddings = lambda chunks: [[0.0] for _ in chunks]
sys.modules.setdefault("rag.embedding_service", _stub)


class ScriptedLLM:
    """Stands in for nodes.generate_json: returns queued responses per schema."""

    def __init__(self):
        self.queues = {}
        self.calls = []  # (schema name, prompt)

    def add(self, schema, *responses):
        self.queues.setdefault(schema, []).extend(responses)

    def count(self, schema):
        return sum(1 for name, _ in self.calls if name == schema.__name__)

    def __call__(self, prompt, schema):
        self.calls.append((schema.__name__, prompt))
        queue = self.queues.get(schema)
        assert queue, f"unexpected {schema.__name__} call"
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeRetriever:
    """Stands in for nodes.retrieve_context: one result list per call."""

    def __init__(self, *results):
        self.results = list(results)
        self.queries = []

    def __call__(self, query, k=3, source=None):
        self.queries.append((query, k))
        assert self.results, "unexpected retrieval call"
        return self.results.pop(0)


def chunk(text, source="doc.pdf", distance=0.5):
    return {"text": text, "source": source, "distance": distance}


@pytest.fixture()
def graph_env(monkeypatch):
    """Fresh graph cache plus scripted LLM; retriever/answer set per test."""
    from agent import graph, nodes

    monkeypatch.setattr(graph, "_graph", None)
    llm = ScriptedLLM()
    monkeypatch.setattr(nodes, "generate_json", llm)
    return llm, nodes, graph
