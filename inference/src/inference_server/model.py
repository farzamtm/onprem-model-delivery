"""The Model Version the server answers with, and its loading state.

Checking the Manifest takes milliseconds and happens before the server starts, so a
broken model folder stops startup with a clear error. Loading the weights takes
seconds to minutes for a large model, so it runs in the background: /health answers
right away and /ready reports when classification is possible. If loading fails, the
process exits (code 3) so Docker or another supervisor restarts it or reports it,
instead of a server that stays up but can never classify.

When the server follows the Assigned Version, the updater loads the next Model Version
into a second ModelSlot while the first keeps answering, then makes it the ActiveModel's
slot in one step (updater.py, Stage 3.5).
"""

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import cast

from inference_server.classifier import Classifier
from inference_server.engines import ENDPOINTS, Engine, Task
from inference_server.generator import Generator
from inference_server.manifest import Manifest, load_manifest

logger = logging.getLogger("inference_server")

# Loads a Model Version into the engine that answers requests (engines.load_engine).
Loader = Callable[[Path], Engine]
LOAD_FAILED_EXIT_CODE = 3


class Status(StrEnum):
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"


def exit_process() -> None:
    """Stop the whole process, from any thread; logs are flushed first."""
    logging.shutdown()
    os._exit(LOAD_FAILED_EXIT_CODE)


class ModelNotReadyError(RuntimeError):
    """The model is still loading, or loading failed."""

    def __init__(self, status: Status) -> None:
        super().__init__(f"model is {status}")
        self.status = status


class WrongTaskError(RuntimeError):
    """The loaded Model Version does another task than the request asks for."""

    def __init__(self, label: str, asked: Task, loaded: Task) -> None:
        super().__init__(f"model {label} answers {ENDPOINTS[loaded]}, not {ENDPOINTS[asked]}")
        self.label = label
        self.asked = asked
        self.loaded = loaded


class ModelBusyError(RuntimeError):
    """The model stayed busy with other requests for longer than the wait limit."""

    def __init__(self, timeout: float) -> None:
        super().__init__(f"model busy for longer than {timeout} s")
        self.timeout = timeout


class ModelSlot:
    """Holds one Model Version: its Manifest at once, its engine once loaded."""

    def __init__(
        self, model_dir: Path, loader: Loader, on_failure: Callable[[], None] = exit_process
    ) -> None:
        """Check the model folder's Manifest; raises ModelFolderError if it's broken."""
        self.model_dir = model_dir
        self.manifest: Manifest = load_manifest(model_dir)
        self._loader = loader
        self._on_failure = on_failure
        self._engine: Engine | None = None
        self._failed = False
        # One request at a time per model: the pipeline isn't documented as thread-safe,
        # and torch already uses every CPU core for a single request.
        self._busy = threading.Lock()
        self._thread = threading.Thread(target=self._load, name="model-loader", daemon=True)

    @property
    def status(self) -> Status:
        if self._engine is not None:
            return Status.READY
        return Status.FAILED if self._failed else Status.LOADING

    @property
    def engine(self) -> Engine | None:
        return self._engine

    @property
    def task(self) -> Task | None:
        """What the loaded engine does ("classify" or "generate"); None until loaded."""
        return None if self._engine is None else self._engine.task

    @contextmanager
    def classifier(self, timeout: float) -> Iterator[Classifier]:
        """The loaded classifier, for one request at a time (see use())."""
        with self.use(timeout, "classify") as engine:
            yield cast(Classifier, engine)  # use() checked engine.task

    @contextmanager
    def generator(self, timeout: float) -> Iterator[Generator]:
        """The loaded text generator, for one request at a time (see use())."""
        with self.use(timeout, "generate") as engine:
            yield cast(Generator, engine)  # use() checked engine.task

    @contextmanager
    def use(self, timeout: float, task: Task) -> Iterator[Engine]:
        """The loaded engine, for one request at a time.

        Raises ModelNotReadyError while the model is loading or after loading failed,
        and WrongTaskError if the engine does another task than `task`. Waits up to
        `timeout` seconds while another request uses the model, then raises
        ModelBusyError, so waiting requests can't hold the server's worker threads
        forever. Waiting requests aren't served in arrival order.
        """
        engine = self._engine
        if engine is None:
            raise ModelNotReadyError(self.status)
        if engine.task != task:
            raise WrongTaskError(self.label, task, engine.task)
        if not self._busy.acquire(timeout=timeout):
            raise ModelBusyError(timeout)
        try:
            yield engine
        finally:
            self._busy.release()

    @property
    def label(self) -> str:
        return f"{self.manifest.model}/{self.manifest.version}"

    def start_loading(self) -> None:
        """Load in a background thread; if that fails, on_failure runs (default: exit)."""
        self._thread.start()

    def load(self) -> None:
        """Load in this thread; raises whatever the loader raises."""
        logger.info("loading model=%s from %s", self.label, self.model_dir)
        started = time.perf_counter()
        self._engine = self._loader(self.model_dir)
        logger.info("model ready model=%s seconds=%.1f", self.label, time.perf_counter() - started)

    def _load(self) -> None:
        try:
            self.load()
        except Exception:
            self._failed = True
            logger.exception("failed to load model=%s, stopping the server", self.label)
            self._on_failure()


class ActiveModel:
    """The ModelSlot that answers requests. The updater replaces it with a loaded one.

    A request reads `slot` once and keeps that slot, so its answer names the Model
    Version that computed it even if a switch happens meanwhile. The old slot is freed
    once its last request ends.
    """

    def __init__(self, slot: ModelSlot) -> None:
        self._slot = slot

    @property
    def slot(self) -> ModelSlot:
        return self._slot

    def switch(self, slot: ModelSlot) -> None:
        """Answer new requests with `slot`, which must be loaded."""
        if slot.status is not Status.READY:
            raise ValueError(f"model={slot.label} is {slot.status}, not ready")
        self._slot = slot
