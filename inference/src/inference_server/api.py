"""HTTP API of the Inference Server.

The customer's own applications call it on their network. The Model Version decides
what the server does: a classification model answers /v1/model/classifier, a language
model answers /v1/model/generative (engines.py); the other endpoint then answers 409.
Every endpoint except /health and /ready needs the API Key as a Bearer token. /ready is
open for Docker and monitoring, and so shows which Model Version is loaded; that is not
secret.
Texts, messages and generated answers are never logged: they are the customer's data.

Run with `inference-server serve`.
"""

import hmac
import logging
import math
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from importlib.metadata import version as package_version
from typing import Annotated

import httpx2
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator

from inference_server.config import Settings
from inference_server.engines import Task, load_engine
from inference_server.generator import FinishReason, Message, PromptTooLongError, Role
from inference_server.logs import RequestIdMiddleware, configure_logging
from inference_server.model import (
    ActiveModel,
    Loader,
    ModelBusyError,
    ModelNotReadyError,
    ModelSlot,
    Status,
    WrongTaskError,
    exit_process,
)
from inference_server.updater import Updater

logger = logging.getLogger("inference_server")

_bearer = HTTPBearer(auto_error=False)
_UNAUTHORIZED = HTTPException(
    status_code=401, detail="missing or invalid API Key", headers={"WWW-Authenticate": "Bearer"}
)
_AUTH_ERROR: dict[int | str, dict[str, object]] = {401: {"description": "API Key missing or wrong"}}
_BUSY_ERROR: dict[int | str, dict[str, object]] = {
    503: {
        "description": "Model still loading, loading failed, or busy with other requests for "
        "longer than INFERENCE_BUSY_TIMEOUT_SECONDS (then with Retry-After)"
    }
}


class ModelInfo(BaseModel):
    model: str
    version: str
    created_at: datetime
    files: int
    total_bytes: int
    status: Status
    task: Task | None = Field(
        description="classify or generate, from the loaded model; null until it is loaded"
    )


class ReadyResponse(BaseModel):
    status: Status
    model: str
    version: str
    task: Task | None


class LabelScoreOut(BaseModel):
    label: str
    score: float


class TextResult(BaseModel):
    labels: list[LabelScoreOut] = Field(description="Every candidate label, best first")


class ClassifyResponse(BaseModel):
    model: str
    version: str
    results: list[TextResult] = Field(description="One entry per text, in request order")


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int


class GenerateResponse(BaseModel):
    model: str
    version: str
    text: str = Field(description="The assistant's answer")
    finish_reason: FinishReason = Field(
        description="stop: the model ended its answer; length: cut off at max_new_tokens"
    )
    usage: Usage


def retry_after_seconds(timeout: float) -> int:
    """Seconds a client should wait before retrying a request the busy model refused."""
    # Half the wait limit: long enough for the running request to finish, short enough
    # not to idle. timeout > 0 (config), so the result is at least 1.
    return math.ceil(timeout / 2)


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def create_app(
    settings: Settings | None = None,
    loader: Loader = load_engine,
    on_load_failure: Callable[[], None] = exit_process,
    hub_transport: httpx2.BaseTransport | None = None,
) -> FastAPI:
    """Build the app; the model folder is read when the server starts.

    Startup fails with ModelFolderError if settings.model_dir isn't a valid Model Version.
    If loading the weights fails later, on_load_failure runs (default: exit the process).
    If settings.follows_assignment, an Updater switches to the customer's Assigned
    Version whenever it changes, without downtime (hub_transport is for tests).
    """
    settings = settings or Settings()  # type: ignore[call-arg]  # api_key comes from the env
    configure_logging(settings.log_level)
    api_key = settings.api_key.get_secret_value().encode()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        slot = ModelSlot(settings.model_dir, loader, on_load_failure)
        app.state.active = ActiveModel(slot)
        slot.start_loading()
        updater = None
        if settings.follows_assignment:
            updater = Updater(settings, app.state.active, loader, hub_transport)
            updater.start()
        app.state.updater = updater
        yield
        if updater is not None:
            updater.stop()

    docs = settings.api_docs
    app = FastAPI(
        title="Inference Server",
        summary="Classifies text with a Model Version loaded from a local folder.",
        version=package_version("inference-server"),
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.add_middleware(RequestIdMiddleware)

    async def current_slot(request: Request) -> ModelSlot:
        """The slot answering this request; a switch meanwhile doesn't change it."""
        return request.app.state.active.slot

    Slot = Annotated[ModelSlot, Depends(current_slot)]

    # async: comparing the key doesn't block, so authentication needs no worker thread.
    async def authenticate(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        """401 unless the request carries the API Key (compared in constant time)."""
        if credentials is None or not hmac.compare_digest(
            credentials.credentials.encode(), api_key
        ):
            logger.warning("rejected request client=%s path=%s", _client(request), request.url.path)
            raise _UNAUTHORIZED

    Label = Annotated[str, Field(min_length=1, max_length=settings.max_label_chars)]
    Text = Annotated[str, Field(min_length=1, max_length=settings.max_text_chars)]

    class ClassifyRequest(BaseModel):
        texts: list[Text] = Field(
            min_length=1, max_length=settings.max_texts, description="Texts to classify"
        )
        labels: list[Label] = Field(
            min_length=1,
            max_length=settings.max_labels,
            description="Candidate labels; each text gets a score for every label",
        )
        multi_label: bool = Field(
            default=False,
            description="false: scores of one text add up to 1 (exactly one label fits). "
            "true: each label is scored on its own (several may fit).",
        )

        @field_validator("labels")
        @classmethod
        def _unique(cls, labels: list[str]) -> list[str]:
            if len(set(labels)) != len(labels):
                raise ValueError("labels must be unique")
            return labels

    MessageText = Annotated[str, Field(min_length=1, max_length=settings.max_message_chars)]

    class MessageIn(BaseModel):
        role: Role
        content: MessageText

    class GenerateRequest(BaseModel):
        messages: list[MessageIn] = Field(
            min_length=1,
            max_length=settings.max_messages,
            description="The chat so far; the model writes the next assistant message",
        )
        max_new_tokens: int = Field(
            default=settings.max_new_tokens,
            ge=1,
            le=settings.max_new_tokens,
            description="Length limit of the answer in tokens",
        )
        temperature: float = Field(
            default=0.0,
            ge=0.0,
            le=2.0,
            description="0: always the most likely answer (repeatable). Higher: more varied.",
        )

    retry_after = str(retry_after_seconds(settings.busy_timeout_seconds))

    @app.exception_handler(WrongTaskError)
    async def _wrong_task(_request: Request, exc: WrongTaskError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(PromptTooLongError)
    async def _prompt_too_long(_request: Request, exc: PromptTooLongError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(ModelNotReadyError)
    async def _not_ready(_request: Request, exc: ModelNotReadyError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": f"model is {exc.status}"})

    @app.exception_handler(ModelBusyError)
    async def _busy(request: Request, exc: ModelBusyError) -> JSONResponse:
        logger.warning("model busy timeout=%.1f path=%r", exc.timeout, request.url.path)
        return JSONResponse(
            status_code=503,
            content={"detail": "model is busy with other requests, retry later"},
            headers={"Retry-After": retry_after},
        )

    # async: status checks answer even while every worker thread waits for the model.
    @app.get("/health", tags=["status"])
    async def health() -> dict[str, str]:
        """Liveness: the process is running. Needs no API Key."""
        return {"status": "ok"}

    @app.get(
        "/ready",
        tags=["status"],
        responses={503: {"description": "Model still loading, or loading failed"}},
    )
    async def ready(slot: Slot) -> JSONResponse:
        """Readiness: 200 once the model is loaded and requests can be answered."""
        manifest = slot.manifest
        body = ReadyResponse(
            status=slot.status, model=manifest.model, version=manifest.version, task=slot.task
        )
        code = 200 if body.status is Status.READY else 503
        return JSONResponse(status_code=code, content=body.model_dump(mode="json"))

    @app.get(
        "/v1/model", tags=["model"], dependencies=[Depends(authenticate)], responses=_AUTH_ERROR
    )
    async def model_info(slot: Slot) -> ModelInfo:
        """The Model Version this server uses, from its Manifest, and its loading status."""
        manifest = slot.manifest
        return ModelInfo(
            model=manifest.model,
            version=manifest.version,
            created_at=manifest.created_at,
            files=len(manifest.files),
            total_bytes=sum(f.size for f in manifest.files),
            status=slot.status,
            task=slot.task,
        )

    @app.post(
        "/v1/model/classifier",
        tags=["classifier"],
        dependencies=[Depends(authenticate)],
        responses={
            **_AUTH_ERROR,
            **_BUSY_ERROR,
            409: {"description": "The Model Version is a language model; use /v1/model/generative"},
        },
    )
    # sync: runs in a worker thread, because it blocks while the model works.
    def classify(body: ClassifyRequest, slot: Slot) -> ClassifyResponse:
        """Score every candidate label for every text (zero-shot classification).

        Limits (texts per request, characters per text, labels) are set with the
        INFERENCE_MAX_* settings; requests beyond them get 422.
        """
        started = time.perf_counter()
        with slot.classifier(settings.busy_timeout_seconds) as classifier:
            scores = classifier.classify(body.texts, body.labels, body.multi_label)
        # Only counts and timing: the texts are the customer's data.
        logger.info(
            "classified model=%s version=%s texts=%d labels=%d multi_label=%s ms=%.0f",
            slot.manifest.model,
            slot.manifest.version,
            len(body.texts),
            len(body.labels),
            body.multi_label,
            (time.perf_counter() - started) * 1000,
        )
        return ClassifyResponse(
            model=slot.manifest.model,
            version=slot.manifest.version,
            results=[
                TextResult(labels=[LabelScoreOut(label=s.label, score=s.score) for s in text])
                for text in scores
            ],
        )

    @app.post(
        "/v1/model/generative",
        tags=["generative"],
        dependencies=[Depends(authenticate)],
        responses={
            **_AUTH_ERROR,
            **_BUSY_ERROR,
            409: {"description": "The Model Version is a classifier; use /v1/model/classifier"},
            422: {"description": "Outside the limits, or the chat doesn't fit the model's context"},
        },
    )
    # sync: runs in a worker thread, because it blocks while the model works.
    def generate(body: GenerateRequest, slot: Slot) -> GenerateResponse:
        """Write the assistant's next message in a chat (needs a language model).

        Limits (messages, characters per message, max_new_tokens) are set with the
        INFERENCE_MAX_* settings; requests beyond them get 422. One request at a time:
        a long answer holds the model, so others wait up to INFERENCE_BUSY_TIMEOUT_SECONDS.
        """
        started = time.perf_counter()
        messages = [Message(m.role, m.content) for m in body.messages]
        with slot.generator(settings.busy_timeout_seconds) as generator:
            result = generator.generate(messages, body.max_new_tokens, body.temperature)
        # Only counts and timing: messages and answers are the customer's data.
        logger.info(
            "generated model=%s version=%s messages=%d prompt_tokens=%d "
            "completion_tokens=%d finish_reason=%s ms=%.0f",
            slot.manifest.model,
            slot.manifest.version,
            len(messages),
            result.prompt_tokens,
            result.completion_tokens,
            result.finish_reason,
            (time.perf_counter() - started) * 1000,
        )
        return GenerateResponse(
            model=slot.manifest.model,
            version=slot.manifest.version,
            text=result.text,
            finish_reason=result.finish_reason,
            usage=Usage(
                prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens
            ),
        )

    return app
