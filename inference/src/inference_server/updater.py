"""Follow the customer's Assigned Version on the Model Hub, without downtime.

Used when INFERENCE_MODEL_VERSION and INFERENCE_MODEL_DIR are unset (ADR 0005, 0006):

- At startup, `resolve_version` picks the Model Version to serve. It is the one in the
  pointer file `<models_dir>/<name>/.current` if that folder is on the volume, else the
  newest complete one on the volume (e.g. from a setup with a pinned version), so a restart or
  an upgrade needs no network. Only with an empty volume does it ask the Model Hub for
  the Assigned Version and download it first.
- While serving, the `Updater` thread asks the Model Hub every
  INFERENCE_UPDATE_INTERVAL_SECONDS. When the Assigned Version differs from the one
  served, it downloads it next to the running one (same download step as on first start: one
  domain, no redirects, every sha256 checked), loads it into a second ModelSlot while
  the old one keeps answering, writes the pointer file and switches in one step. Model
  Versions other than the new and the replaced one are then deleted.
- Rolling back is assigning the previous version again: it is still on the volume, so
  it is only loaded.

Anything that goes wrong (Model Hub unreachable, download refused, loading fails) is
logged and the server keeps answering with the Model Version it has. A version that
failed for a reason a retry won't fix is skipped until the process restarts. Loading
needs memory for both models at once; if that kills the process, a marker file
`.<version>.load-failed` stops the restarted server from trying it again in a loop.
"""

import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx2

from inference_server.config import Settings
from inference_server.download import (
    DownloadError,
    HubModel,
    TemporaryDownloadError,
    assigned_version,
    fetch_version,
    hub_model,
)
from inference_server.manifest import Manifest, ModelFolderError, check_name, load_manifest
from inference_server.model import ActiveModel, Loader, ModelSlot, Status

logger = logging.getLogger("inference_server")

POINTER_FILENAME = ".current"
_WAIT_FOR_LOAD_SECONDS = 1.0


def read_pointer(model_root: Path) -> str | None:
    """The Model Version in the pointer file in model_root; None if missing or unreadable."""
    path = model_root / POINTER_FILENAME
    try:
        return check_name(json.loads(path.read_text())["version"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("ignoring unreadable pointer file path=%s error=%r", path, str(exc))
        return None


def write_pointer(model_root: Path, version: str) -> None:
    """Replace the pointer file in one step, so a crash leaves the old or the new one."""
    path = model_root / POINTER_FILENAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": version}))
    os.replace(tmp, path)


def versions_on_volume(model_root: Path, model: str) -> list[Manifest]:
    """The complete Model Versions of `model` in model_root, each in a folder named after it.

    Anything else there (hidden files, folders without a valid Manifest, a Model Version
    copied under another name) is not one of ours and is left out.
    """
    if not model_root.is_dir():
        return []
    found = []
    for folder in sorted(model_root.iterdir()):
        if folder.name.startswith(".") or not folder.is_dir():
            continue
        try:
            manifest = load_manifest(folder)
        except ModelFolderError:
            continue
        if (manifest.model, manifest.version) == (model, folder.name):
            found.append(manifest)
    return found


def resolve_version(
    settings: Settings,
    download: bool,
    transport: httpx2.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """The model folder to serve at startup when following the Assigned Version.

    Without network: the version in the pointer file if it's on the volume, else the
    newest complete Model Version on the volume (e.g. left by a setup with a pinned version); the
    updater then switches to the Assigned Version once serving. Only with an empty
    volume, and with `download`, is the Assigned Version downloaded first. Raises
    DownloadError if there is nothing to serve.
    """
    hub = hub_model(settings)
    root = settings.models_dir / hub.model
    version = read_pointer(root)
    if version is not None and (root / version).is_dir():
        logger.info(
            "serving model=%s/%s from %s; updates follow the Assigned Version",
            hub.model,
            version,
            root,
        )
        return root / version
    on_volume = versions_on_volume(root, hub.model)
    if on_volume:
        newest = max(on_volume, key=lambda manifest: manifest.created_at).version
        logger.info(
            "no pointer file, serving the newest model=%s/%s on the volume; updates follow "
            "the Assigned Version",
            hub.model,
            newest,
        )
        write_pointer(root, newest)
        return root / newest
    if not download:
        raise DownloadError(
            f"no Model Version of {hub.model} in {root} yet: start with --fetch to download "
            "the Assigned Version"
        )
    version = assigned_version(hub, transport, sleep)
    if version is None:
        raise DownloadError(
            f"no Model Version of {hub.model} is assigned to this customer: assign one on "
            "the Model Hub (model-hub assign) or set INFERENCE_MODEL_VERSION"
        )
    logger.info("Assigned Version model=%s/%s, first start", hub.model, version)
    root.mkdir(parents=True, exist_ok=True)
    fetch_version(hub.source(version), root / version, transport, sleep)
    write_pointer(root, version)
    return root / version


class Updater:
    """Background thread: switches the ActiveModel to the Assigned Version when it changes."""

    def __init__(
        self,
        settings: Settings,
        active: ActiveModel,
        loader: Loader,
        transport: httpx2.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._hub: HubModel = hub_model(settings)
        self._root = settings.models_dir / self._hub.model
        self._interval = settings.update_interval_seconds
        self._delete_old = settings.delete_old_versions
        self._active = active
        self._loader = loader
        self._transport = transport
        self._sleep = sleep
        self._skipped: set[str] = set()  # versions a retry won't fix, until restart
        self._loading_marker: Path | None = None
        self._marker_lock = threading.Lock()  # stop() and _load() both touch the marker
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="model-updater", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Stop polling and never switch again; a load in progress isn't a crash.

        Doesn't wait for the thread: a download or load can take minutes, and the process
        is ending. A cut-off download resumes on the next start; the marker of a load in
        progress is removed here, so the next start tries that version again.
        """
        with self._marker_lock:
            self._stop.set()
            if self._loading_marker is not None:
                self._loading_marker.unlink(missing_ok=True)
                self._loading_marker = None

    def _run(self) -> None:
        """Check as soon as the first model is loaded, then every interval."""
        while not self._stop.is_set():
            if self._active.slot.status is Status.READY:
                self.check()
                self._stop.wait(self._interval)
            else:
                self._stop.wait(_WAIT_FOR_LOAD_SECONDS)

    def check(self) -> None:
        """Ask for the Assigned Version once and switch to it if it changed. Never raises."""
        try:
            self._check()
        except Exception:
            logger.exception(
                "update check failed model=%s, still serving it", self._active.slot.label
            )

    def _check(self) -> None:
        current = self._active.slot.manifest.version
        try:
            assigned = assigned_version(self._hub, self._transport, self._sleep, attempts=1)
        except DownloadError as exc:
            logger.warning(
                "cannot ask the Model Hub for the Assigned Version: %s; still serving model=%s/%s",
                exc,
                self._hub.model,
                current,
            )
            return
        if assigned is None or assigned == current:
            logger.debug("Assigned Version model=%s/%s unchanged", self._hub.model, current)
            return
        if assigned in self._skipped:
            logger.debug(
                "Assigned Version model=%s/%s skipped, it failed before", self._hub.model, assigned
            )
            return
        self._switch(current, assigned)

    def _switch(self, current: str, version: str) -> None:
        source = self._hub.source(version)
        logger.info(
            "Assigned Version changed model=%s from=%s to=%s, updating in the background",
            self._hub.model,
            current,
            version,
        )
        started = time.perf_counter()
        model_dir = self._root / version
        try:
            fetch_version(source, model_dir, self._transport, self._sleep)
        except TemporaryDownloadError as exc:
            logger.warning(
                "download of model=%s paused: %s; resuming at next check", source.label, exc
            )
            return
        except DownloadError as exc:
            self._skip(version, f"download failed: {exc}")
            return
        slot = self._load(model_dir, source.label, version)
        if slot is None:
            return
        # Pointer first: if it can't be written, keep serving the old version, so the
        # volume never names another version than the one served.
        write_pointer(self._root, version)
        self._active.switch(slot)
        logger.info(
            "switched model=%s from=%s to=%s seconds=%.1f",
            self._hub.model,
            current,
            version,
            time.perf_counter() - started,
        )
        if self._delete_old:
            self._delete_versions_except({version, current})

    def _load(self, model_dir: Path, label: str, version: str) -> ModelSlot | None:
        """The new Model Version, loaded while the old one keeps serving; None if that fails
        or the server is stopping."""
        marker = self._root / f".{version}.load-failed"
        if marker.exists():
            self._skip(
                version,
                f"an earlier attempt to load it stopped the server (out of memory?). "
                f"Delete {marker} to try again",
            )
            return None
        with self._marker_lock:
            if self._stop.is_set():
                return None
            marker.write_text("loading started; if this file remains, loading stopped the server\n")
            self._loading_marker = marker
        try:
            slot = ModelSlot(model_dir, self._loader)
            slot.load()
        except Exception as exc:  # broken folder, unreadable weights, out of memory
            logger.exception("failed to load model=%s", label)
            self._skip(version, f"loading failed: {exc}")
            return None
        finally:
            with self._marker_lock:
                self._loading_marker = None
                marker.unlink(missing_ok=True)
        if self._stop.is_set():
            return None
        if slot.task != self._active.slot.task:
            # The customer's applications call the endpoint for the current kind; a
            # classifier becoming a language model is a new model name, not an update.
            self._skip(
                version,
                f"it answers {slot.task} requests, the served version {self._active.slot.task}",
            )
            return None
        return slot

    def _skip(self, version: str, reason: str) -> None:
        self._skipped.add(version)
        logger.error(
            "not switching to model=%s/%s: %s. Still serving model=%s; this version is "
            "skipped until the server restarts",
            self._hub.model,
            version,
            reason,
            self._active.slot.label,
        )

    def _delete_versions_except(self, keep: set[str]) -> None:
        """Free disk space: delete this model's other complete Model Versions on the volume.

        Only folders versions_on_volume() recognises are deleted; anything else stays.
        """
        for manifest in versions_on_volume(self._root, self._hub.model):
            if manifest.version in keep:
                continue
            shutil.rmtree(self._root / manifest.version)
            logger.info(
                "deleted old model=%s/%s bytes=%d to free disk space",
                self._hub.model,
                manifest.version,
                sum(f.size for f in manifest.files),
            )
