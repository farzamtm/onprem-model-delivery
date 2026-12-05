import io
import logging
import logging.config
from collections.abc import Iterator

import pytest

from model_hub import logs


@pytest.fixture
def isolated_loggers() -> Iterator[None]:
    """Start without handlers and restore the loggers afterwards, for the other tests."""
    names = (logs.APP_LOGGER, "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {}
    for name in names:
        logger = logging.getLogger(name)
        saved[name] = (logger.handlers[:], logger.level, logger.propagate, logger.filters[:])
        logger.handlers.clear()
    yield
    for name, (handlers, level, propagate, filters) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers[:], logger.filters[:] = handlers, filters
        logger.setLevel(level)
        logger.propagate = propagate


def _formatted(record: logging.LogRecord) -> str:
    logs.RequestIdFilter().filter(record)
    return logs.UTCFormatter(logs.FORMAT).format(record)


def test_lines_have_utc_timestamps_and_the_request_id() -> None:
    record = logging.LogRecord("model_hub", logging.INFO, "x", 1, "ready", None, None)
    record.created, record.msecs = 0.0, 7.0  # 1970-01-01 00:00:00.007 UTC
    token = logs.request_id.set("abc-1")
    try:
        line = _formatted(record)
    finally:
        logs.request_id.reset(token)
    assert line == "1970-01-01T00:00:00.007Z INFO model_hub request_id=abc-1 ready"


def test_lines_outside_a_request_show_a_dash() -> None:
    record = logging.LogRecord("model_hub", logging.INFO, "x", 1, "loading", None, None)
    assert "request_id=- loading" in _formatted(record)


def test_access_log_drops_query_strings() -> None:
    args = ("10.0.0.1:5000", "GET", "/health?token=secret", "1.1", 200)
    record = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, "%s %s %s %s %d", args, None)
    logs.StripQueryFilter().filter(record)
    assert record.getMessage() == "10.0.0.1:5000 GET /health 1.1 200"


def test_other_records_pass_the_query_filter_unchanged() -> None:
    record = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, "plain %s", ("a?b",), None)
    logs.StripQueryFilter().filter(record)
    assert record.getMessage() == "plain a?b"


def test_configure_logging_sets_the_level_and_runs_once(
    isolated_loggers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    logs.configure_logging("WARNING")
    logs.configure_logging("DEBUG")  # ignored: already configured

    app = logging.getLogger(logs.APP_LOGGER)
    assert len(app.handlers) == 1
    assert app.level == logging.WARNING
    app.info("hidden")
    app.warning("shown")
    assert "hidden" not in out.getvalue()
    assert "WARNING model_hub request_id=- shown" in out.getvalue()


def test_uvicorn_lines_use_the_same_format(
    isolated_loggers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    logging.config.dictConfig(logs.log_config("INFO"))
    logging.getLogger("uvicorn.error").info("Started server process")
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "10.0.0.1:1", "GET", "/ready?x=1", "1.1", 200
    )
    lines = out.getvalue().splitlines()
    assert lines[0].endswith("INFO uvicorn.error request_id=- Started server process")
    assert lines[1].endswith('request_id=- 10.0.0.1:1 - "GET /ready HTTP/1.1" 200')


def test_non_http_traffic_passes_the_middleware_untouched() -> None:
    import asyncio

    seen: list[str] = []

    async def app(scope: dict[str, object], _receive: object, _send: object) -> None:
        seen.append(str(scope["type"]))

    asyncio.run(logs.RequestIdMiddleware(app)({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]
