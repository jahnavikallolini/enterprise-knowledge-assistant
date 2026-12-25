"""
SQLite persistence for conversations and messages (standard library only).

Independent of FastAPI and LangGraph. Only final user questions, final
assistant answers and their returned citations ({source, text}) are stored:
never retrieved chunks, distances, verifier output or unverified drafts.

Connections are short-lived (one per call) and every write runs in a single
BEGIN IMMEDIATE transaction, so a turn is saved completely or not at all.
WAL journal mode is mandatory; initialization fails loudly without it.

Location: CONVERSATION_DB_PATH, else a per-user application-data directory
(see default_db_path), outside the repository.
"""
import json
import logging
import os
import posixpath
import random
import re
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH_ENV = "CONVERSATION_DB_PATH"

BACKEND_DIR = Path(__file__).resolve().parent.parent
APP_DIR_NAME = "enterprise-knowledge-assistant"
DB_FILENAME = "conversations.sqlite3"

SCHEMA_VERSION = 1
BUSY_TIMEOUT_SECONDS = 30
ASSISTANT_KINDS = ("answer", "no_answer")

# Resource limits. A "turn" is one user message plus its assistant reply.
# Appends beyond the limit are refused (nothing is ever deleted silently), and
# reads never return more than the limit allows, even for a conversation that
# was written before the limit existed.
MAX_TURNS_PER_CONVERSATION = 100
MAX_MESSAGES_PER_TURN = 2

# One statement per entry: they run inside a single BEGIN IMMEDIATE transaction
# (SQLite DDL is transactional), so the schema is created completely or not at
# all and user_version is only bumped together with it.
_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS conversations (
        id         TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id TEXT NOT NULL
                        REFERENCES conversations(id) ON DELETE CASCADE,
        role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        content         TEXT NOT NULL CHECK (length(content) > 0),
        kind            TEXT CHECK (kind IS NULL
                                    OR kind IN ('answer', 'no_answer')),
        sources_json    TEXT CHECK (sources_json IS NULL
                                    OR json_valid(sources_json)),
        created_at      TEXT NOT NULL,
        -- kind and citations only make sense on assistant messages
        CHECK (role = 'assistant'
               OR (kind IS NULL AND sources_json IS NULL))
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_messages_conversation
        ON messages (conversation_id, id)
    """,
)

# Initialization retry policy (see _retry_busy).
INIT_RETRY_SECONDS = 10.0
INIT_RETRY_BASE_DELAY = 0.02
INIT_RETRY_MAX_DELAY = 0.25


class InvalidConversationId(ValueError):
    """The conversation id is not a valid UUID4."""


class ConversationNotFound(LookupError):
    """No conversation exists with this id."""


class UnsupportedSchemaVersion(RuntimeError):
    """The database was created by a newer version of the application."""


class ConversationFull(RuntimeError):
    """The conversation already holds MAX_TURNS_PER_CONVERSATION turns."""


class WalUnavailable(RuntimeError):
    """SQLite could not switch the database to WAL mode, which is required."""


# --- configuration -----------------------------------------------------------
def default_db_path(platform: str | None = None,
                    environ=None,
                    home: Path | None = None) -> Path:
    """
    The default location: a per-user application-data directory, deliberately
    outside the repository (which may sit in a OneDrive/Dropbox folder, where
    a sync client can interfere with SQLite and its -wal/-shm files).

    Pure function of its arguments (defaults: the real platform, environment
    and home directory), so every branch is testable. It never looks at the
    current working directory.
    """
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)

    if platform.startswith("win"):
        local = (environ.get("LOCALAPPDATA") or "").strip()
        base = Path(local) if local else home / "AppData" / "Local"

    elif platform == "darwin":
        base = home / "Library" / "Application Support"

    else:
        xdg = (environ.get("XDG_DATA_HOME") or "").strip()

        # The XDG spec says a relative XDG_DATA_HOME must be ignored. posixpath
        # keeps this check identical whichever OS evaluates it.
        if xdg and (posixpath.isabs(xdg) or Path(xdg).is_absolute()):
            base = Path(xdg)
        else:
            base = home / ".local" / "share"

    return base / APP_DIR_NAME / DB_FILENAME


def get_db_path() -> Path:
    """
    Resolve the database path on every call. Priority:

    1. CONVERSATION_DB_PATH, if set and not blank. A relative value is resolved
       against the backend directory, never the current working directory.
    2. The per-user application-data path from default_db_path().
    """
    configured = os.environ.get(DB_PATH_ENV, "").strip()

    if not configured:
        return default_db_path()

    path = Path(configured).expanduser()

    if not path.is_absolute():
        path = BACKEND_DIR / path

    return path.resolve()


def looks_onedrive_synced(path: Path | str, environ=None) -> bool:
    """
    Heuristic: is this path inside a OneDrive folder? True if it is under a
    directory named by the OneDrive* environment variables, or if any path
    component is named "OneDrive..." (for example "OneDrive - Contoso").
    """
    environ = os.environ if environ is None else environ
    resolved = os.path.normcase(os.path.abspath(str(path)))

    if any(part.lower().startswith("onedrive")
           for part in Path(resolved).parts):
        return True

    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        root = (environ.get(name) or "").strip()

        if not root:
            continue

        root = os.path.normcase(os.path.abspath(root))

        try:
            if os.path.commonpath([resolved, root]) == root:
                return True
        except ValueError:      # different drives
            continue

    return False


_initialized: set[str] = set()
_init_lock = threading.Lock()
_sleep = time.sleep   # indirection so tests can run the retry loop instantly


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    """True for SQLITE_BUSY / SQLITE_LOCKED ("database is locked")."""
    code = getattr(exc, "sqlite_errorcode", None)

    if code is not None:
        return (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)

    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _retry_busy(operation):
    """
    Run `operation`, retrying only on "database is locked"/busy errors, with
    short exponential backoff and jitter, until INIT_RETRY_SECONDS have passed.
    The last error is then re-raised, so retries are always bounded.
    """
    deadline = time.monotonic() + INIT_RETRY_SECONDS
    delay = INIT_RETRY_BASE_DELAY

    while True:
        try:
            return operation()
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or time.monotonic() >= deadline:
                raise

            _sleep(delay * random.uniform(0.5, 1.5))
            delay = min(delay * 2, INIT_RETRY_MAX_DELAY)


def _check_schema_version(version: int, db_path: Path) -> None:
    if version > SCHEMA_VERSION:
        raise UnsupportedSchemaVersion(
            f"{db_path} has schema version {version}, but this application "
            f"only supports up to version {SCHEMA_VERSION}. Refusing to modify "
            f"it; upgrade the application or use a different "
            f"{DB_PATH_ENV}."
        )


def _initialize_once(db_path: Path) -> None:
    with closing(_open(db_path)) as conn:
        # Never touch (not even switch the journal mode of) a newer database.
        _check_schema_version(
            conn.execute("PRAGMA user_version").fetchone()[0], db_path)

        # WAL is required: the design relies on readers never blocking the
        # writer and on consistent snapshots. Switching to WAL is the one step
        # SQLite does not guard with the busy timeout: a concurrent switch
        # fails at once with "database is locked". The caller retries; the
        # winner's WAL setting persists in the file, so a retry finds it
        # already on and skips the switch.
        if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]

            if mode.lower() != "wal":
                # No fallback and no opt-out. Raised before anything is
                # created, so the path is never recorded as initialized.
                raise WalUnavailable(
                    f"SQLite could not enable WAL mode for {db_path} "
                    f"(journal mode stayed '{mode}'). This usually means the "
                    f"file is on a filesystem that does not support WAL "
                    f"shared memory, such as a network share or a "
                    f"synchronised folder (OneDrive, Dropbox). Point "
                    f"{DB_PATH_ENV} at a local, non-synchronised directory."
                )

        # Schema creation runs under one write lock (this honours the busy
        # timeout). The version is re-read inside the lock, so exactly one
        # process creates the schema and the others see it already done.
        conn.execute("BEGIN IMMEDIATE")

        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            _check_schema_version(version, db_path)

            if version < SCHEMA_VERSION:
                for statement in _SCHEMA_STATEMENTS:
                    conn.execute(statement)

                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

            conn.execute("COMMIT")

        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def _initialize_database(db_path: Path) -> None:
    """
    Create the directory and schema. Safe against simultaneous callers in any
    number of threads or processes: SQLite's own file locking is the
    cross-process coordinator (no lock file, no platform-specific code), the
    schema is created in one transaction, and the WAL switch is retried.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _retry_busy(lambda: _initialize_once(db_path))


def init_db(path: Path | str | None = None) -> Path:
    """Create the parent directory and schema if needed. Safe to call repeatedly."""
    db_path = Path(path) if path is not None else get_db_path()

    if looks_onedrive_synced(db_path):
        logger.warning(
            "The conversation database %s appears to be inside a OneDrive "
            "folder. Sync clients can lock or upload SQLite and its -wal/-shm "
            "files mid-write, risking 'database is locked' errors or a "
            "corrupt copy. Set %s to a local, non-synchronised directory.",
            db_path, DB_PATH_ENV)

    # Serializes initialization inside this process (the lock covers the whole
    # operation). A path is recorded as initialized only after it succeeded.
    with _init_lock:
        _initialize_database(db_path)
        _initialized.add(str(db_path))

    return db_path


def _open(db_path: Path) -> sqlite3.Connection:
    # isolation_level=None: autocommit, so transactions are explicit.
    conn = sqlite3.connect(
        str(db_path),
        timeout=BUSY_TIMEOUT_SECONDS,
        isolation_level=None
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # per-connection setting
    return conn


def _connect() -> sqlite3.Connection:
    db_path = get_db_path()

    if str(db_path) not in _initialized or not db_path.exists():
        init_db(db_path)

    return _open(db_path)


# --- helpers -----------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def generate_conversation_id() -> str:
    return str(uuid.uuid4())


# 36-character hyphenated or 32-character bare hex, nothing else. uuid.UUID()
# alone also accepts braces, "urn:uuid:" and, through int(), stray whitespace
# and underscores: all of which would name the same row under many spellings.
_UUID_TEXT = re.compile(
    r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?"
    r"[0-9a-fA-F]{12}"
)


def normalize_conversation_id(conversation_id) -> str:
    """The canonical (lowercase, hyphenated) form of a valid UUID4, or raise
    InvalidConversationId. This is the only form stored or returned."""
    return _validate_id(conversation_id)


def _validate_id(conversation_id: str) -> str:
    """Return the canonical lowercase UUID4 string, or raise."""
    text = conversation_id if isinstance(conversation_id, str) else ""

    if not _UUID_TEXT.fullmatch(text):
        raise InvalidConversationId("Invalid conversation id.")

    try:
        parsed = uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        raise InvalidConversationId("Invalid conversation id.") from None

    if parsed.version != 4:
        raise InvalidConversationId("Invalid conversation id.")

    return str(parsed)


def _is_utf8_encodable(value: str) -> bool:
    """False for text holding a lone surrogate, which SQLite cannot store."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False

    return True


def _clean_sources(sources) -> str | None:
    """
    Keep only {source, text} from each citation, so distances and any other
    internals can never be persisted. Returns JSON text or None.
    """
    if sources is None:
        return None

    cleaned = []

    for item in sources:
        try:
            source, text = item["source"], item["text"]
        except (KeyError, TypeError):
            raise ValueError("Each citation needs 'source' and 'text'.") from None

        if not isinstance(source, str) or not isinstance(text, str):
            raise ValueError("Citations need string 'source' and 'text'.")

        if not (_is_utf8_encodable(source) and _is_utf8_encodable(text)):
            raise ValueError("Citations must be valid Unicode text.")

        cleaned.append({"source": source, "text": text})

    return json.dumps(cleaned, ensure_ascii=False)


def _validate_turn(question, answer, kind):
    for name, value in (("question", question), ("answer", answer)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string.")

        # Checked here, not only by SQL: length() stops at the first NUL, so
        # the CHECK constraint alone would reject only some of these.
        if "\x00" in value:
            raise ValueError(f"{name} must not contain NUL characters.")

        if not _is_utf8_encodable(value):
            raise ValueError(f"{name} must be valid Unicode text.")

    if kind not in ASSISTANT_KINDS:
        raise ValueError(f"kind must be one of {ASSISTANT_KINDS}.")


def _insert_message(conn, conversation_id, role, content, kind, sources_json, now):
    conn.execute(
        "INSERT INTO messages "
        "(conversation_id, role, content, kind, sources_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (conversation_id, role, content, kind, sources_json, now)
    )


def _write_turn(conn, conversation_id, question, answer, kind, sources_json,
                *, new_conversation):
    """Run one whole turn inside a BEGIN IMMEDIATE transaction."""
    now = _now()
    conn.execute("BEGIN IMMEDIATE")

    try:
        if new_conversation:
            conn.execute(
                "INSERT INTO conversations (id, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (conversation_id, now, now)
            )
        else:
            exists = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()

            if exists is None:
                raise ConversationNotFound("Conversation not found.")

            # Counted under the write lock taken by BEGIN IMMEDIATE, so two
            # concurrent appends can never both see room for the last turn.
            turns = conn.execute(
                "SELECT COUNT(*) FROM messages "
                "WHERE conversation_id = ? AND role = 'user'",
                (conversation_id,)
            ).fetchone()[0]

            if turns >= MAX_TURNS_PER_CONVERSATION:
                raise ConversationFull(
                    f"Conversation already has {turns} turns "
                    f"(limit {MAX_TURNS_PER_CONVERSATION}).")

        _insert_message(conn, conversation_id, "user", question, None, None, now)
        _insert_message(conn, conversation_id, "assistant", answer, kind,
                        sources_json, now)
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id)
        )
        conn.execute("COMMIT")

    except BaseException:
        # Undo everything from this turn, including a just-created conversation.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _message_dict(row: sqlite3.Row) -> dict:
    sources = row["sources_json"]

    return {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "kind": row["kind"],
        "sources": json.loads(sources) if sources is not None else None,
        "created_at": row["created_at"],
    }


# --- public API --------------------------------------------------------------
def start_conversation(question: str, answer: str, kind: str,
                       sources: list[dict] | None = None) -> str:
    """
    Create a conversation with a server-generated UUID4 and save its first
    turn in one transaction. Nothing is written unless the whole turn is saved,
    so no empty conversation is ever left behind. Returns the new id.
    """
    _validate_turn(question, answer, kind)
    sources_json = _clean_sources(sources)
    conversation_id = generate_conversation_id()

    with closing(_connect()) as conn:
        _write_turn(conn, conversation_id, question, answer, kind, sources_json,
                    new_conversation=True)

    return conversation_id


def append_turn(conversation_id: str, question: str, answer: str, kind: str,
                sources: list[dict] | None = None) -> None:
    """
    Atomically append a user message and its assistant reply to an existing
    conversation. Raises ConversationNotFound if it does not exist and
    InvalidConversationId if the id is malformed. On any failure nothing from
    this turn is kept.
    """
    conversation_id = _validate_id(conversation_id)
    _validate_turn(question, answer, kind)
    sources_json = _clean_sources(sources)

    with closing(_connect()) as conn:
        _write_turn(conn, conversation_id, question, answer, kind, sources_json,
                    new_conversation=False)


def get_recent_messages(conversation_id: str, limit: int) -> list[dict]:
    """The last `limit` messages, oldest first. Unknown conversation: []."""
    conversation_id = _validate_id(conversation_id)

    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer.")

    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (conversation_id, limit)
        ).fetchall()

    return [_message_dict(row) for row in reversed(rows)]


def get_conversation(conversation_id: str) -> dict | None:
    """The conversation with all its messages (oldest first), or None."""
    conversation_id = _validate_id(conversation_id)

    with closing(_connect()) as conn:
        # One read transaction: in WAL mode both queries see the same
        # snapshot, even if a turn is saved or the conversation deleted
        # between them.
        conn.execute("BEGIN")

        try:
            conversation = conn.execute(
                "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()

            if conversation is None:
                return None

            # Bounded: the newest messages up to the per-conversation limit,
            # returned oldest first. Conversations written through this module
            # never exceed the limit; this protects older, larger ones.
            rows = list(reversed(conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (conversation_id,
                 MAX_TURNS_PER_CONVERSATION * MAX_MESSAGES_PER_TURN)
            ).fetchall()))

        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")

    return {
        "id": conversation["id"],
        "created_at": conversation["created_at"],
        "updated_at": conversation["updated_at"],
        "messages": [_message_dict(row) for row in rows],
    }


def conversation_exists(conversation_id: str) -> bool:
    conversation_id = _validate_id(conversation_id)

    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone() is not None


def delete_conversation(conversation_id: str) -> bool:
    """Delete a conversation and (by cascade) its messages. True if it existed."""
    conversation_id = _validate_id(conversation_id)

    with closing(_connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            deleted = conn.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            ).rowcount
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    return deleted > 0


def count_turns(conversation_id: str) -> int:
    """Number of turns (user messages) in a conversation (0 if none)."""
    conversation_id = _validate_id(conversation_id)

    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM messages "
            "WHERE conversation_id = ? AND role = 'user'",
            (conversation_id,)
        ).fetchone()[0]


def count_messages(conversation_id: str) -> int:
    """Number of messages in a conversation (0 if it does not exist)."""
    conversation_id = _validate_id(conversation_id)

    with closing(_connect()) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM messages WHERE conversation_id = ?",
            (conversation_id,)
        ).fetchone()[0]
