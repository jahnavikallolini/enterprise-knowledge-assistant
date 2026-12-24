"""
The single JSON representation used for untrusted data inside prompts.

Both the prompt builders (agent/prompts.py) and the history size budget
(agent/history.py) use this module, so the number that is budgeted is the text
that is sent. Do not call json.dumps with other settings for prompt data.
"""
import json

# ensure_ascii=True escapes every non-ASCII character (U+2028, U+0085, ...), so
# no text can read as a line break, a role line or a boundary marker.
JSON_SETTINGS = {"ensure_ascii": True, "indent": 2}

HISTORY_KEY = "history"
QUESTION_KEY = "latest_question"


def untrusted_json(payload: dict) -> str:
    return json.dumps(payload, **JSON_SETTINGS)


def history_document(history: list[dict]) -> str:
    """The serialized document holding `history`, as embedded in the prompt."""
    return untrusted_json({HISTORY_KEY: history})
