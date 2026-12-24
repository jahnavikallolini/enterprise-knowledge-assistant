"""Worker for the multi-process initialization test.

Stdlib only and deliberately independent of conftest, so a spawned child does
not run the suite's setup. Not a test module.
"""
import os
import sys

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(db_path, barrier, results):
    sys.path.insert(0, BACKEND_DIR)
    os.environ["CONVERSATION_DB_PATH"] = db_path
    from database import conversation_store as cs

    try:
        barrier.wait(timeout=60)          # everyone is imported and ready: go
        cs.init_db()
        conversation_id = cs.start_conversation("q", "a", "answer")
        results.put(("ok", conversation_id))
    except BaseException as exc:          # report everything to the parent
        results.put(("error", f"{type(exc).__name__}: {exc}"))
