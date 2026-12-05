"""Logging for the Model Hub: one line per event on stdout, ready for Docker.

    2026-12-02T10:15:03.412Z INFO model_hub request_id=3f9c… download finished customer=…

- One format for our own lines and uvicorn's (server and access log), timestamps in
  UTC, the level set with MODEL_HUB_LOG_LEVEL.
- Every request gets a request id: the caller's X-Request-ID if it's a safe token,
  otherwise a new one. It is in every line logged while handling the request and is
  returned in the X-Request-ID response header, so a customer's report can be matched
  to our lines.
- The access log drops query strings: a careless caller might put a secret there.

Never log secrets: Customer Tokens appear only by their id (tok_…); see CLAUDE.md.
The Inference Server has the same module (inference/src/inference_server/logs.py);
keep them alike.
"""

import logging
import logging.config
import re
import time
import uuid
from contextvars import ContextVar
from typing import Any

APP_LOGGER = "model_hub"
REQUEST_ID_HEADER = "x-request-id"
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

FORMAT = "%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s"

request_id: ContextVar[str] = ContextVar("request_id", default="-")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class UTCFormatter(logging.Formatter):
    """ISO 8601 timestamps in UTC with milliseconds, e.g. 2026-12-02T10:15:03.412Z."""

    converter = time.gmtime

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", self.converter(record.created))
        return f"{stamp}.{int(record.msecs):03d}Z"


class RequestIdFilter(logging.Filter):
    """Adds the current request id (or '-') to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


class StripQueryFilter(logging.Filter):
    """Removes the query string from uvicorn's access log lines."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            record.args = (*args[:2], args[2].split("?", 1)[0], *args[3:])
        return True


def log_config(level: str = "INFO") -> dict[str, Any]:
    """logging.config.dictConfig settings for our logger and uvicorn's (pass to uvicorn.run)."""
    handler = {
        "class": "logging.StreamHandler",
        "stream": "ext://sys.stdout",
        "formatter": "default",
        "filters": ["request_id"],
    }
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "()": UTCFormatter,
                "format": FORMAT,
            }
        },
        "filters": {
            "request_id": {"()": RequestIdFilter},
            "strip_query": {"()": StripQueryFilter},
        },
        "handlers": {
            "default": handler,
            "access": {**handler, "filters": ["request_id", "strip_query"]},
        },
        "loggers": {
            APP_LOGGER: {"handlers": ["default"], "level": level},
            "uvicorn": {"handlers": ["default"], "level": level, "propagate": False},
            "uvicorn.error": {"level": level},
            "uvicorn.access": {"handlers": ["access"], "level": level, "propagate": False},
        },
    }


def configure_logging(level: str = "INFO") -> None:
    """Apply log_config, unless the host process already gave our logger a handler."""
    if logging.getLogger(APP_LOGGER).handlers:
        return
    logging.config.dictConfig(log_config(level))


class RequestIdMiddleware:
    """ASGI middleware: sets the request id for the whole request and returns it."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = dict(scope["headers"]).get(REQUEST_ID_HEADER.encode(), b"").decode("latin-1")
        rid = incoming if _SAFE_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
        token = request_id.set(rid)

        async def send_with_id(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"x-request-id", rid.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            request_id.reset(token)
