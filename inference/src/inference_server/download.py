"""Download a Model Version from the Model Hub into the model folder (Stage 3).

Runs before the server starts: `inference-server fetch`, or `inference-server serve
--fetch` as the Docker image does. It is the only code that goes online, and it talks
only to the configured Model Hub: no redirects are followed (they could point to
another host, which the customer's firewall blocks), and the Customer Token is never
logged. Serving itself stays offline.

1. If the model folder already holds the requested Model Version, nothing is
   downloaded and the Model Hub isn't contacted.
2. A lock file next to the model folder stops two containers sharing a volume from
   downloading at the same time; the second waits and then finds the model present.
3. The Manifest is fetched and checked with the same rules as at startup (names,
   paths, allowed file types, safetensors weights) before any file is downloaded.
4. Files go into a hidden partial folder next to the model folder. A file cut off by
   a lost connection or a stopped container is resumed where it ended (HTTP Range).
   Every file's sha256 must match the Manifest.
5. Only when every file matches, manifest.json is written and the partial folder is
   renamed to the model folder in one step. So the model folder exists only complete.

Failures end the process with one of two exit codes (Docker restarts it either way):
4 = worth retrying (Model Hub unreachable or answering 5xx; the next start resumes),
5 = needs a person (wrong Customer Token, unknown Model Version, redirect, bad Manifest,
sha256 mismatch, broken model folder). A file that fails its sha256 check twice leaves a
marker next to the model folder, so restarts don't download gigabytes again and again.
"""

import errno
import fcntl
import hashlib
import logging
import os
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.metadata import version as package_version
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx2
from pydantic import BaseModel, SecretStr, ValidationError, field_validator

from inference_server.config import Settings
from inference_server.manifest import (
    MANIFEST_FILENAME,
    Manifest,
    ManifestFile,
    ModelFolderError,
    check_name,
    check_weights,
    load_manifest,
)

logger = logging.getLogger("inference_server")

CHUNK_SIZE = 1024 * 1024
ATTEMPTS = 5  # per request; a restarted container resumes after that
_PROGRESS_STEP = 0.1  # log large files every 10%
_LARGE_FILE = 100 * 1024 * 1024


class DownloadError(RuntimeError):
    """The Model Version could not be downloaded and a person must act; the message says why."""

    exit_code = 5


class TemporaryDownloadError(DownloadError):
    """The Model Hub couldn't be reached or kept failing; a later start resumes."""

    exit_code = 4


class _RetryableError(Exception):
    """A failure worth another attempt: lost connection, 5xx, cut-off file."""


class _ChecksumMismatchError(Exception):
    """A completely downloaded file whose sha256 differs from the Manifest's."""


@dataclass(frozen=True)
class HubModel:
    """A model on the Model Hub, and the Customer Token to ask about it."""

    url: str
    token: SecretStr
    model: str

    @property
    def assigned_url(self) -> str:
        return f"{self.url}/v1/models/{self.model}/assigned"

    def source(self, version: str) -> "HubSource":
        """Where to download one Model Version of this model from."""
        return HubSource(self.url, self.token, self.model, version)


@dataclass(frozen=True)
class HubSource(HubModel):
    """Where to download a Model Version from, and with which Customer Token."""

    version: str

    @property
    def label(self) -> str:
        return f"{self.model}/{self.version}"

    @property
    def _base_url(self) -> str:
        return f"{self.url}/v1/models/{self.model}/{self.version}"

    @property
    def manifest_url(self) -> str:
        return f"{self._base_url}/manifest"

    def file_url(self, path: str) -> str:
        return f"{self._base_url}/files/{quote(path)}"

    def is_for(self, manifest: Manifest) -> bool:
        """True if the Manifest describes the Model Version this source asks for."""
        return (manifest.model, manifest.version) == (self.model, self.version)


def hub_source(settings: Settings) -> HubSource:
    """The download source from settings; DownloadError names any missing setting."""
    hub = _hub_model(settings, need_version=True)
    return hub.source(settings.model_version)  # type: ignore[arg-type]  # checked above


def hub_model(settings: Settings) -> HubModel:
    """The model on the Model Hub from settings, without a version (to ask for the assigned one)."""
    return _hub_model(settings, need_version=False)


def _hub_model(settings: Settings, need_version: bool) -> HubModel:
    url, name = settings.hub_url, settings.model_name
    token = settings.hub_token
    if token is None and settings.hub_token_file is not None:
        token = _read_token_file(settings.hub_token_file)
    required = [
        ("INFERENCE_HUB_URL", url),
        ("INFERENCE_MODEL_NAME", name),
        ("INFERENCE_MODEL_VERSION", settings.model_version if need_version else "not needed"),
        ("INFERENCE_HUB_TOKEN or INFERENCE_HUB_TOKEN_FILE", token),
    ]
    missing = [setting for setting, value in required if not value]
    if missing:
        raise DownloadError("to download the model, set " + ", ".join(missing))
    return HubModel(url, token, name)  # type: ignore[arg-type]  # all checked above


def _read_token_file(path: Path) -> SecretStr:
    try:
        token = path.read_text().strip()
    except OSError as exc:
        raise DownloadError(f"cannot read INFERENCE_HUB_TOKEN_FILE {path}: {exc}") from exc
    if not token:
        raise DownloadError(f"INFERENCE_HUB_TOKEN_FILE {path} is empty")
    return SecretStr(token)


def hub_client(source: HubModel, transport: httpx2.BaseTransport | None = None) -> httpx2.Client:
    """An HTTP client for the Model Hub that never follows redirects."""
    return httpx2.Client(
        headers={
            "Authorization": f"Bearer {source.token.get_secret_value()}",
            "User-Agent": f"inference-server/{package_version('inference-server')}",
        },
        timeout=httpx2.Timeout(60.0, connect=10.0),
        follow_redirects=False,
        transport=transport,
    )


def fetch_model(
    settings: Settings,
    transport: httpx2.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Manifest:
    """Make sure settings.model_dir holds the configured Model Version; download it if not.

    Raises DownloadError (or TemporaryDownloadError) with a clear message if that's not
    possible, including when the volume can't be written (full, read-only, wrong owner).
    """
    return fetch_version(hub_source(settings), settings.model_dir, transport, sleep)


def fetch_version(
    source: HubSource,
    model_dir: Path,
    transport: httpx2.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Manifest:
    """Make sure model_dir holds the Model Version of source; download it if not."""
    try:
        return _fetch(source, model_dir, transport, sleep)
    except OSError as exc:
        raise _volume_error(exc, model_dir) from exc


class _Assignment(BaseModel):
    model: str
    version: str | None

    @field_validator("version")
    @classmethod
    def _valid_version(cls, value: str | None) -> str | None:
        return None if value is None else check_name(value)


def assigned_version(
    hub: HubModel,
    transport: httpx2.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = ATTEMPTS,
) -> str | None:
    """The customer's Assigned Version of hub.model on the Model Hub; None if none is assigned.

    Raises TemporaryDownloadError if the Model Hub can't be reached after `attempts`
    tries, DownloadError if it refuses (wrong token, unknown model) or answers nonsense.
    """
    with hub_client(hub, transport) as client:
        raw = _retry(
            lambda: _get(client, hub.assigned_url, hub.model, "Assigned Version"),
            "Assigned Version",
            sleep,
            attempts,
        )
    try:
        assignment = _Assignment.model_validate_json(raw)
    except ValidationError as exc:
        raise DownloadError(f"the Model Hub sent an unusable Assigned Version: {exc}") from exc
    if assignment.model != hub.model:
        raise DownloadError(
            f"asked for the Assigned Version of {hub.model}, got one for {assignment.model}"
        )
    return assignment.version


def _volume_error(exc: OSError, model_dir: Path) -> DownloadError:
    where = exc.filename or model_dir.parent
    if exc.errno == errno.ENOSPC:
        return DownloadError(
            f"disk full while writing {where}: free space on the volume, then restart; "
            "the download resumes where it stopped"
        )
    return DownloadError(
        f"cannot write to {where}: {exc.strerror or exc}; check that the volume is "
        "mounted writable for the container user (uid 10001)"
    )


def _fetch(
    source: HubSource,
    model_dir: Path,
    transport: httpx2.BaseTransport | None,
    sleep: Callable[[float], None],
) -> Manifest:
    present = _present(model_dir, source)
    if present is not None:
        logger.info("model=%s already in %s, nothing to download", source.label, model_dir)
        return present
    model_dir.parent.mkdir(parents=True, exist_ok=True)
    with _lock(model_dir), hub_client(source, transport) as client:
        present = _present(model_dir, source)  # another container may have finished meanwhile
        if present is not None:
            logger.info("model=%s was downloaded by another process", source.label)
            return present
        _refuse_after_checksum_failure(model_dir)
        return _download(client, source, model_dir, sleep)


def _present(model_dir: Path, source: HubSource) -> Manifest | None:
    """The Manifest if model_dir holds the requested Model Version; None if it's absent."""
    if not model_dir.exists():
        return None
    try:
        manifest = load_manifest(model_dir)
    except ModelFolderError as exc:
        # Never delete it: it wasn't put there by a download (those appear only complete).
        raise DownloadError(
            f"{model_dir} exists but is not a complete Model Version ({exc}); "
            "remove it to download the model again"
        ) from exc
    if not source.is_for(manifest):
        raise DownloadError(
            f"{model_dir} holds {manifest.model}/{manifest.version}, expected {source.label}"
        )
    return manifest


def _failure_marker(model_dir: Path) -> Path:
    return model_dir.parent / f".{model_dir.name}.sha256-failed"


def _refuse_after_checksum_failure(model_dir: Path) -> None:
    """Stop at once if an earlier start found a file the Model Hub serves wrongly."""
    marker = _failure_marker(model_dir)
    if marker.exists():
        raise DownloadError(
            f"an earlier download failed its sha256 check ({marker.read_text().strip()}): "
            "the Model Hub serves a file that doesn't match its Manifest. Report it to the "
            f"Model Hub's operators; once fixed, delete {marker} to download again"
        )


@contextmanager
def _lock(model_dir: Path) -> Iterator[None]:
    """Exclusive lock next to model_dir; released when the process ends, even on a crash."""
    with (model_dir.parent / f".{model_dir.name}.lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("another process is downloading into %s, waiting for it", model_dir)
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _download(
    client: httpx2.Client, source: HubSource, model_dir: Path, sleep: Callable[[float], None]
) -> Manifest:
    started = time.perf_counter()
    raw = _retry(
        lambda: _get(client, source.manifest_url, source.label, "Manifest"), "Manifest", sleep
    )
    manifest = _parse_manifest(raw, source)
    partial = model_dir.parent / f".{model_dir.name}.partial"
    partial.mkdir(exist_ok=True)
    _check_disk_space(partial, manifest)
    total = sum(f.size for f in manifest.files)
    logger.info(
        "downloading model=%s files=%d bytes=%d from %s",
        source.label,
        len(manifest.files),
        total,
        source.url,
    )
    for entry in manifest.files:
        target = partial / entry.path
        target.parent.mkdir(parents=True, exist_ok=True)
        _download_checked(
            lambda e=entry, t=target: _download_file(client, source, e, t),
            entry,
            _failure_marker(model_dir),
            sleep,
        )

    (partial / MANIFEST_FILENAME).write_bytes(raw)
    os.replace(partial, model_dir)  # one step: the model folder appears complete or not at all
    _fsync_dir(model_dir.parent)
    logger.info(
        "model=%s downloaded, every sha256 matches, seconds=%.1f",
        source.label,
        time.perf_counter() - started,
    )
    return load_manifest(model_dir)


def _download_checked(
    download: Callable[[], None],
    entry: ManifestFile,
    marker: Path,
    sleep: Callable[[float], None],
) -> None:
    """Download one file; a sha256 mismatch gets one fresh attempt, then leaves the marker.

    Over TLS a mismatch is almost never a transmission error, so a second one means the
    Model Hub's file is wrong: downloading it again on every restart would only waste
    the customer's bandwidth.
    """
    try:
        _retry(download, entry.path, sleep)
        return
    except _ChecksumMismatchError:
        logger.warning(
            "%s: sha256 does not match the Manifest, downloading it once more", entry.path
        )
    try:
        _retry(download, entry.path, sleep)
    except _ChecksumMismatchError as exc:
        marker.write_text(f"{entry.path}: expected sha256 {entry.sha256}, got {exc}\n")
        raise DownloadError(
            f"{entry.path}: sha256 does not match the Manifest, twice; file discarded. "
            f"The Model Hub's file is wrong; restarts won't download it again until {marker} "
            "is deleted"
        ) from exc


def _retry[T](
    action: Callable[[], T], what: str, sleep: Callable[[float], None], attempts: int = ATTEMPTS
) -> T:
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except (_RetryableError, httpx2.RequestError) as exc:  # incl. timeouts, bad encoding
            reason = str(exc) or type(exc).__name__
            if attempt == attempts:
                raise TemporaryDownloadError(
                    f"{what}: {reason} (gave up after {attempts} attempts)"
                ) from exc
            delay = min(2 ** (attempt - 1), 30)
            logger.warning("%s: %s, attempt %d, retrying in %ds", what, reason, attempt, delay)
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def _check_status(response: httpx2.Response, label: str, what: str) -> None:
    """Return for 200/206; raise _RetryableError or DownloadError for anything else."""
    code = response.status_code
    if code in (200, 206):
        return
    if 300 <= code < 400:
        target = _origin(response.headers.get("location", ""))
        raise DownloadError(
            f"{what}: the Model Hub answered {code} with a redirect to {target}; "
            "redirects are refused, because the firewall allows only the Model Hub's domain"
        )
    if code == 401:
        raise DownloadError("the Model Hub refused the Customer Token (401): check it")
    if code == 403:
        raise DownloadError(f"the Customer Token may not download {label} (403)")
    if code == 404:
        raise DownloadError(f"{what}: not found on the Model Hub for {label} (404)")
    if code == 429 or code >= 500:
        raise _RetryableError(f"the Model Hub answered {code}")
    raise DownloadError(f"{what}: unexpected answer {code} from the Model Hub")


def _origin(url: str) -> str:
    """Only scheme://host[:port] of a URL: a redirect target may carry a signed access key."""
    try:
        parts = urlsplit(url)
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "an unreadable address"
    if not parts.scheme or not parts.hostname:
        return "an address without a host"
    return f"{parts.scheme}://{parts.hostname}{port}"


def _get(client: httpx2.Client, url: str, label: str, what: str) -> bytes:
    response = client.get(url)
    _check_status(response, label, what)
    return response.content


def _parse_manifest(raw: bytes, source: HubSource) -> Manifest:
    try:
        manifest = Manifest.model_validate_json(raw)
        check_weights(manifest, "Manifest from the Model Hub")
    except (ValidationError, ModelFolderError) as exc:
        raise DownloadError(f"the Model Hub sent an unusable Manifest: {exc}") from exc
    if not source.is_for(manifest):
        raise DownloadError(
            f"asked for {source.label}, the Manifest is for {manifest.model}/{manifest.version}"
        )
    return manifest


def _check_disk_space(partial: Path, manifest: Manifest) -> None:
    have = sum(_size(partial / f.path) for f in manifest.files)
    needed = sum(f.size for f in manifest.files) - have
    free = shutil.disk_usage(partial).free
    if needed > free:
        raise DownloadError(
            f"not enough disk space in {partial.parent}: need {needed / 1e9:.2f} GB more, "
            f"{free / 1e9:.2f} GB free"
        )


def _size(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0


def _download_file(
    client: httpx2.Client, source: HubSource, entry: ManifestFile, target: Path
) -> None:
    """Download one file into target, resuming a partial one; check size and sha256."""
    done = _size(target)
    if done > entry.size:
        target.unlink()
        done = 0
    digest = hashlib.sha256()
    if done:
        _hash_file(target, digest)
    if done == entry.size:
        if digest.hexdigest() == entry.sha256:
            logger.info("%s already downloaded, sha256 matches", entry.path)
            return
        target.unlink()
        done, digest = 0, hashlib.sha256()

    headers = {"Range": f"bytes={done}-"} if done else {}
    if done:
        logger.info("%s: resuming at byte %d of %d", entry.path, done, entry.size)
    with client.stream("GET", source.file_url(entry.path), headers=headers) as response:
        _check_status(response, source.label, entry.path)
        if done and not _resumes_at(response, done):  # range ignored: start over
            done, digest = 0, hashlib.sha256()
        with target.open("ab" if done else "wb") as fh:
            progress = _Progress(entry, done)
            for chunk in response.iter_bytes(CHUNK_SIZE):
                if done + len(chunk) > entry.size:
                    raise _RetryableError(f"more bytes than the Manifest's {entry.size}")
                fh.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress.update(done)
            fh.flush()
            os.fsync(fh.fileno())

    if done != entry.size:
        raise _RetryableError(f"connection ended at byte {done} of {entry.size}")
    if digest.hexdigest() != entry.sha256:
        target.unlink()
        raise _ChecksumMismatchError(digest.hexdigest())
    logger.info("%s downloaded, sha256 matches", entry.path)


def _resumes_at(response: httpx2.Response, offset: int) -> bool:
    content_range = response.headers.get("content-range", "")
    return response.status_code == 206 and content_range.startswith(f"bytes {offset}-")


def _hash_file(path: Path, digest: "hashlib._Hash") -> None:
    """Feed the bytes already on disk into digest, so a resumed file is fully checked."""
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_SIZE):
            digest.update(chunk)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class _Progress:
    """Logs the progress of a large file every 10%, so a long download shows it's alive."""

    def __init__(self, entry: ManifestFile, done: int) -> None:
        self._entry = entry
        self._next = done + entry.size * _PROGRESS_STEP
        self._enabled = entry.size >= _LARGE_FILE

    def update(self, done: int) -> None:
        if self._enabled and done >= self._next:
            percent = 100 * done // self._entry.size
            logger.info(
                "%s: %d%% (%d of %d bytes)", self._entry.path, percent, done, self._entry.size
            )
            self._next += self._entry.size * _PROGRESS_STEP
