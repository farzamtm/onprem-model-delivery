"""HTTP API of the Model Hub.

Every file is streamed by the hub itself and never redirected, so customers only
ever talk to our one allowed domain (docs/adr/0001).

Run with `model-hub serve`, or: uvicorn --factory model_hub.api:create_app
"""

import contextlib
import logging
import time
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from importlib.metadata import version as package_version
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from starlette.concurrency import iterate_in_threadpool

from model_hub.assignments import AssignmentStore
from model_hub.config import Settings
from model_hub.jsonstore import InvalidFileError
from model_hub.logs import RequestIdMiddleware, configure_logging
from model_hub.manifest import Manifest
from model_hub.names import InvalidNameError, ModelVersion, validate_model_name
from model_hub.ranges import ByteRange, RangeNotSatisfiableError, parse_range
from model_hub.storage import NotFoundError, create_storage
from model_hub.tokens import TokenRecord, TokenStore

logger = logging.getLogger("model_hub")

_bearer = HTTPBearer(auto_error=False)
_UNAUTHORIZED = HTTPException(
    status_code=401, detail="missing or invalid token", headers={"WWW-Authenticate": "Bearer"}
)


_AUTH_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"description": "Customer Token missing, unknown or revoked"},
    403: {"description": "The token is not allowed to use this model (also for unknown models)"},
}
_NOT_FOUND = {404: {"description": "Unknown Model Version, or file not in its Manifest"}}


class AssignedVersion(BaseModel):
    """The Assigned Version of a model for the caller's customer; nulls if none is assigned."""

    model: str
    version: str | None
    assigned_at: datetime | None


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_readable(store: TokenStore | AssignmentStore, what: str) -> None:
    """Fail at startup, not on every request, if a store's file is unreadable or broken."""
    try:
        store.records()
    except PermissionError as exc:
        raise RuntimeError(
            f"cannot read the {what} {store.path}. Run the hub as the user that "
            "owns it (docker compose: set HUB_UID and HUB_GID, see hub/README.md)."
        ) from exc
    except InvalidFileError as exc:
        raise RuntimeError(str(exc)) from exc


async def _audited(chunks: Iterator[bytes], what: str) -> AsyncIterator[bytes]:
    """Pass the file's chunks on and log how the transfer ended and how much was sent.

    The "download" line is written when the transfer starts; this adds "finished",
    "aborted" (the client went away) or "failed" (the file couldn't be read).
    An async generator, because Starlette cancels the response when the client
    disconnects: the cancellation reaches this `finally`, which also closes the file.
    A plain generator would stay open and unlogged until garbage collection.
    """
    sent, started, outcome = 0, time.perf_counter(), "aborted"
    try:
        async for chunk in iterate_in_threadpool(chunks):
            sent += len(chunk)
            yield chunk
        outcome = "finished"
    except OSError as exc:
        outcome = f"failed error={exc.strerror or exc!r}"
        raise
    finally:
        _close(chunks)
        log = logger.info if outcome == "finished" else logger.warning
        log(
            "download %s %s bytes_sent=%d seconds=%.1f",
            outcome,
            what,
            sent,
            time.perf_counter() - started,
        )


def _close(chunks: Iterator[bytes]) -> None:
    """Close the file's generator; skipped if a worker thread is still inside it."""
    close = getattr(chunks, "close", None)
    if close is None:
        return
    # "generator already executing": it closes itself when that read returns.
    with contextlib.suppress(ValueError):
        close()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level)
    storage = create_storage(settings)
    tokens = TokenStore(settings.tokens_file)
    _check_readable(tokens, "tokens file")
    assignments = AssignmentStore(settings.assignments_file)
    _check_readable(assignments, "assignments file")

    docs = settings.api_docs
    app = FastAPI(
        title="Model Hub",
        summary="Private, token-protected Model Hub serving versioned ML models over one domain.",
        version=package_version("model-hub"),
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.add_middleware(RequestIdMiddleware)
    app.state.settings = settings

    def authenticate(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> TokenRecord:
        """The caller's Customer Token; 401 if it's missing, unknown or revoked."""
        if credentials is None:
            logger.warning("missing token client=%s path=%r", _client(request), request.url.path)
            raise _UNAUTHORIZED
        token = tokens.authenticate(credentials.credentials)
        if token is None:
            logger.warning("rejected token client=%s path=%r", _client(request), request.url.path)
            raise _UNAUTHORIZED
        return token

    AuthToken = Annotated[TokenRecord, Depends(authenticate)]

    def allowed_model(model: str, token: AuthToken) -> str:
        """The requested model name, if this token may use it; otherwise 403."""
        validate_model_name(model)
        if not token.allows(model):
            logger.warning(
                "forbidden customer=%s token=%s model=%s", token.customer, token.id, model
            )
            raise HTTPException(status_code=403, detail="token is not allowed to access this model")
        return model

    AllowedModel = Annotated[str, Depends(allowed_model)]

    @app.exception_handler(NotFoundError)
    @app.exception_handler(InvalidNameError)
    async def _not_found(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "not found"})

    @app.get("/health", tags=["status"])
    def health() -> dict[str, str]:
        """Liveness check. Needs no token."""
        return {"status": "ok"}

    @app.get("/v1/models", tags=["models"], responses={401: _AUTH_ERRORS[401]})
    def list_models(token: AuthToken) -> dict[str, list[str]]:
        """Models this Customer Token may download."""
        return {"models": [m for m in storage.list_models() if token.allows(m)]}

    @app.get(
        "/v1/models/{model}/versions", tags=["models"], responses={**_AUTH_ERRORS, **_NOT_FOUND}
    )
    def list_versions(model: AllowedModel) -> dict[str, object]:
        """Published Model Versions of a model, oldest name first."""
        versions = storage.list_versions(model)
        if not versions:
            raise NotFoundError(model)
        return {"model": model, "versions": versions}

    @app.get(
        "/v1/models/{model}/{version}/manifest",
        tags=["models"],
        responses={**_AUTH_ERRORS, **_NOT_FOUND},
    )
    def get_manifest(model: AllowedModel, version: str) -> Manifest:
        """The Manifest of a Model Version: every file with its size and sha256.

        Clients download the listed files and check each sha256.
        """
        return storage.read_manifest(ModelVersion(model, version))

    @app.get(
        "/v1/models/{model}/assigned",
        tags=["models"],
        responses={
            200: {"description": "The Assigned Version, or nulls if none is assigned"},
            **_AUTH_ERRORS,
            404: {"description": "Unknown model (no published Model Version), or invalid name"},
        },
    )
    def get_assigned(model: AllowedModel, token: AuthToken) -> AssignedVersion:
        """The Model Version this customer's Inference Servers should serve.

        Set per customer with `model-hub assign`; Inference Servers poll it and switch
        when it changes (assigning an older version rolls back). With nothing assigned,
        `version` is null and the Inference Server keeps the Model Version it has.
        """
        if not storage.list_versions(model):  # a typo shouldn't look like "nothing assigned"
            raise NotFoundError(model)
        assigned = assignments.get(token.customer, model)
        logger.info(
            "assignment customer=%s token=%s model=%s version=%s",
            token.customer,
            token.id,
            model,
            assigned.version if assigned else "none",
        )
        if assigned is None:
            return AssignedVersion(model=model, version=None, assigned_at=None)
        return AssignedVersion(
            model=model, version=assigned.version, assigned_at=assigned.assigned_at
        )

    file_route = "/v1/models/{model}/{version}/files/{path:path}"

    file_responses: dict[int | str, dict[str, object]] = {
        200: {
            "description": "The whole file, streamed by the hub (never a redirect)",
            "content": {"application/octet-stream": {}},
        },
        206: {"description": "Part of the file, for a `Range: bytes=start-end` request (resume)"},
        **_AUTH_ERRORS,
        **_NOT_FOUND,
        416: {"description": "The requested range starts beyond the end of the file"},
    }

    @app.get(file_route, operation_id="download_file", tags=["files"], responses=file_responses)
    @app.head(file_route, operation_id="file_info", tags=["files"], responses=file_responses)
    def get_file(
        request: Request, model: AllowedModel, version: str, path: str, token: AuthToken
    ) -> Response:
        """Download one file of a Model Version (GET), or only its headers (HEAD).

        Supports `Range` to resume interrupted downloads. Headers carry the file's
        sha256 as `ETag` and `X-Checksum-Sha256`. Every download is written to the
        audit log.
        """
        model_version = ModelVersion(model, version)
        entry = storage.read_manifest(model_version).get_file(path)
        if entry is None:  # only files listed in the Manifest can be downloaded
            raise NotFoundError(path)

        headers = {
            "Accept-Ranges": "bytes",
            "ETag": f'"{entry.sha256}"',
            "X-Checksum-Sha256": entry.sha256,
        }
        try:
            requested = parse_range(request.headers.get("range"), entry.size)
        except RangeNotSatisfiableError:
            headers["Content-Range"] = f"bytes */{entry.size}"
            return Response(status_code=416, headers=headers)

        byte_range = requested or ByteRange.whole(entry.size)
        status = 200
        if requested is not None:
            status = 206
            headers["Content-Range"] = byte_range.content_range(entry.size)
        headers["Content-Length"] = str(byte_range.length)

        if request.method == "HEAD":
            return Response(status_code=status, headers=headers)

        what = (
            f"customer={token.customer} token={token.id} model={model} "
            f"version={version} file={path}"
        )
        logger.info(
            "download %s bytes=%d-%d/%d", what, byte_range.start, byte_range.end, entry.size
        )
        chunks = storage.iter_file(model_version, path, byte_range, settings.chunk_size)
        return StreamingResponse(
            _audited(chunks, what),
            status_code=status,
            headers=headers,
            media_type="application/octet-stream",
        )

    return app
