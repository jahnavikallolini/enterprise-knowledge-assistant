"""
Application-level handling of request validation errors.

FastAPI's default 422 response echoes the rejected input. When that input
holds a lone UTF-16 surrogate (legal in JSON as "\\ud800", impossible in
UTF-8) the response itself cannot be encoded, so a client error turned into a
500. This handler builds the response from sanitized parts only:

  * `loc`, `msg` and `type` of every error are kept (surrogates in them are
    replaced with U+FFFD);
  * `input` is echoed only when it is a short, plain, encodable scalar; text
    that cannot be encoded is replaced by a fixed placeholder, and anything
    else (objects, long text) is omitted;
  * `ctx` (which can carry exception objects) and `url` are never included.

The shape stays FastAPI's: {"detail": [{"type", "loc", "msg", "input"?}]}.
"""
import logging
import re

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

INVALID_UNICODE_PLACEHOLDER = "<invalid Unicode>"
MAX_ECHOED_INPUT_CHARS = 100

_SURROGATES = re.compile("[\ud800-\udfff]")
_REPLACEMENT = "\ufffd"


def _has_surrogate(value) -> bool:
    """True if a lone surrogate hides anywhere in the (nested) value."""
    if isinstance(value, str):
        return _SURROGATES.search(value) is not None

    if isinstance(value, dict):
        return any(_has_surrogate(k) or _has_surrogate(v)
                   for k, v in value.items())

    if isinstance(value, (list, tuple)):
        return any(_has_surrogate(v) for v in value)

    return False


def _safe_text(value) -> str:
    return _SURROGATES.sub(_REPLACEMENT, str(value))


def _safe_loc(loc) -> list:
    return [part if isinstance(part, int) else _safe_text(part) for part in loc]


def _echoable_input(value):
    """(include, value): whether to echo the input, and what to show."""
    if _has_surrogate(value):
        return True, INVALID_UNICODE_PLACEHOLDER

    if value is None or isinstance(value, (bool, int, float)):
        return True, value

    if isinstance(value, str) and len(value) <= MAX_ECHOED_INPUT_CHARS:
        return True, value

    return False, None


def sanitized_errors(errors) -> list[dict]:
    result = []

    for error in errors:
        item = {
            "type": _safe_text(error.get("type", "value_error")),
            "loc": _safe_loc(error.get("loc", ())),
            "msg": _safe_text(error.get("msg", "Invalid request.")),
        }

        if "input" in error:
            include, shown = _echoable_input(error["input"])

            if include:
                item["input"] = shown

        result.append(item)

    return result


async def request_validation_handler(request: Request,
                                     exc: RequestValidationError) -> JSONResponse:
    # The details can hold user text, so only their locations and types are logged.
    logger.info("Rejected request to %s: %s", request.url.path,
                [(".".join(map(str, e.get("loc", ()))), e.get("type"))
                 for e in exc.errors()])

    return JSONResponse(
        status_code=422,
        content={"detail": sanitized_errors(exc.errors())}
    )


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, request_validation_handler)
