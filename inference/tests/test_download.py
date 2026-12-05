import errno
import fcntl
import hashlib
import json
import logging
import re
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr

from inference_server import download
from inference_server.config import Settings
from inference_server.download import (
    DownloadError,
    TemporaryDownloadError,
    fetch_model,
    hub_source,
)
from tests.conftest import API_KEY, write_manifest
from tests.fake_hub import HUB_TOKEN, HUB_URL, FakeHub


@pytest.fixture
def published(tmp_path: Path) -> Path:
    """The Model Version as published on the (fake) Model Hub."""
    folder = tmp_path / "hub" / "demo-model" / "v1"
    (folder / "tokenizer").mkdir(parents=True)
    (folder / "config.json").write_text('{"model_type": "bart"}')
    (folder / "tokenizer" / "vocab.json").write_text('{"a": 0}')
    (folder / "model.safetensors").write_bytes(bytes(range(256)) * 4)
    write_manifest(folder)
    return folder


@pytest.fixture
def hub(published: Path) -> FakeHub:
    return FakeHub(published)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        api_key=API_KEY,
        hub_url=HUB_URL,
        hub_token=HUB_TOKEN,
        model_name="demo-model",
        model_version="v1",
        models_dir=tmp_path / "volume",
    )


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def fetch(hub: FakeHub, settings: Settings, sleeps: list[float]) -> Callable[[], object]:
    return lambda: fetch_model(settings, transport=hub.transport, sleep=sleeps.append)


def partial_dir(settings: Settings) -> Path:
    return settings.model_dir.parent / ".v1.partial"


def assert_complete(settings: Settings, published: Path) -> None:
    for file in published.rglob("*"):
        if file.is_file():
            rel = file.relative_to(published)
            assert (settings.model_dir / rel).read_bytes() == file.read_bytes(), rel
    assert not partial_dir(settings).exists()


# --- The normal cases -----------------------------------------------------------------


def test_downloads_missing_model_version(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, published: Path
) -> None:
    manifest = fetch()

    assert settings.model_dir == settings.models_dir / "demo-model" / "v1"
    assert_complete(settings, published)
    assert manifest.model == "demo-model"  # type: ignore[attr-defined]
    assert hub.requests[0].url.path == "/v1/models/demo-model/v1/manifest"
    assert all(r.url.host == "hub.example.com" for r in hub.requests)
    assert hub.requests[0].headers["user-agent"].startswith("inference-server/")


def test_present_model_version_needs_no_network(
    fetch: Callable[[], object], hub: FakeHub, caplog: pytest.LogCaptureFixture
) -> None:
    fetch()
    hub.requests.clear()

    with caplog.at_level(logging.INFO, "inference_server"):
        fetch()

    assert hub.requests == []
    assert "already in" in caplog.text


def test_files_in_subfolders_and_urls_are_quoted(
    published: Path, settings: Settings, sleeps: list[float]
) -> None:
    (published / "extra notes.md").write_text("hello")
    write_manifest(published)
    hub = FakeHub(published)

    fetch_model(settings, transport=hub.transport, sleep=sleeps.append)

    assert (settings.model_dir / "extra notes.md").read_text() == "hello"
    assert (settings.model_dir / "tokenizer" / "vocab.json").is_file()
    assert hub.file_requests("extra notes.md")[0].url.raw_path.endswith(b"extra%20notes.md")


def test_large_files_log_progress(
    fetch: Callable[[], object], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(download, "_LARGE_FILE", 1000)
    monkeypatch.setattr(download, "CHUNK_SIZE", 128)

    with caplog.at_level(logging.INFO, "inference_server"):
        fetch()

    assert "model.safetensors: 50% (512 of 1024 bytes)" in caplog.text
    assert "config.json: " not in caplog.text.replace("config.json downloaded", "")


# --- Resuming and retrying ------------------------------------------------------------


def test_resumes_a_cut_off_file(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, published: Path
) -> None:
    partial = partial_dir(settings)
    partial.mkdir(parents=True)
    (partial / "model.safetensors").write_bytes(
        (published / "model.safetensors").read_bytes()[:300]
    )

    fetch()

    [request] = hub.file_requests("model.safetensors")
    assert request.headers["range"] == "bytes=300-"
    assert_complete(settings, published)


def test_complete_file_in_partial_folder_is_not_downloaded_again(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, published: Path
) -> None:
    partial = partial_dir(settings)
    partial.mkdir(parents=True)
    shutil.copy(published / "model.safetensors", partial / "model.safetensors")

    fetch()

    assert hub.file_requests("model.safetensors") == []
    assert_complete(settings, published)


@pytest.mark.parametrize(
    "content", [b"\xff" * 1024, b"\xff" * 2000], ids=["same-size-wrong-bytes", "too-large"]
)
def test_wrong_file_in_partial_folder_is_downloaded_again(
    fetch: Callable[[], object],
    hub: FakeHub,
    settings: Settings,
    published: Path,
    content: bytes,
) -> None:
    partial = partial_dir(settings)
    partial.mkdir(parents=True)
    (partial / "model.safetensors").write_bytes(content)

    fetch()

    [request] = hub.file_requests("model.safetensors")
    assert "range" not in request.headers
    assert_complete(settings, published)


def test_hub_ignoring_range_starts_the_file_over(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, published: Path
) -> None:
    partial = partial_dir(settings)
    partial.mkdir(parents=True)
    (partial / "model.safetensors").write_bytes(b"\0" * 100)  # wrong bytes, would not match
    hub.ignore_range = True

    fetch()

    assert_complete(settings, published)


def test_lost_connection_is_retried_and_resumed(
    fetch: Callable[[], object],
    hub: FakeHub,
    settings: Settings,
    published: Path,
    sleeps: list[float],
) -> None:
    hub.cut_once["model.safetensors"] = 400
    hub.reset_once["config.json"] = 5

    fetch()

    ranges = [r.headers.get("range") for r in hub.file_requests("model.safetensors")]
    assert ranges == [None, "bytes=400-"]
    # The mock transport raises before any byte arrives, so this retry starts at byte 0.
    assert len(hub.file_requests("config.json")) == 2
    assert sleeps == [1, 1]
    assert_complete(settings, published)


def test_server_errors_are_retried_with_backoff(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, sleeps: list[float]
) -> None:
    hub.statuses = [503, 429]
    fetch()
    assert sleeps == [1, 2]
    assert settings.model_dir.is_dir()


def test_gives_up_after_repeated_errors(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, sleeps: list[float]
) -> None:
    hub.statuses = [503] * 10

    with pytest.raises(
        TemporaryDownloadError, match=r"Manifest: the Model Hub answered 503 \(gave up"
    ) as error:
        fetch()

    assert error.value.exit_code == 4

    assert sleeps == [1, 2, 4, 8]
    assert not settings.model_dir.exists()


# --- Checks that protect the model folder ---------------------------------------------


def test_file_with_wrong_sha256_is_never_put_in_place(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, sleeps: list[float]
) -> None:
    hub.corrupt.add("model.safetensors")

    with pytest.raises(DownloadError, match=r"model\.safetensors: sha256 does not match") as error:
        fetch()

    assert error.value.exit_code == 5  # needs a person, not another download
    assert not isinstance(error.value, TemporaryDownloadError)
    assert not settings.model_dir.exists()
    assert not (partial_dir(settings) / "model.safetensors").exists()
    assert len(hub.file_requests("model.safetensors")) == 2  # one fresh retry, then stop
    assert sleeps == []


def test_after_a_sha256_failure_restarts_download_nothing(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings
) -> None:
    hub.corrupt.add("model.safetensors")
    with pytest.raises(DownloadError):
        fetch()
    marker = settings.model_dir.parent / ".v1.sha256-failed"
    assert "model.safetensors: expected sha256" in marker.read_text()
    hub.requests.clear()

    with pytest.raises(DownloadError, match=r"earlier download failed its sha256 check"):
        fetch()  # the next container start
    assert hub.requests == []

    hub.corrupt.clear()  # the Model Hub is fixed and the operator deletes the marker
    marker.unlink()
    fetch()
    assert settings.model_dir.is_dir()


def test_one_sha256_mismatch_is_retried(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, published: Path
) -> None:
    hub.corrupt_once.add("model.safetensors")
    fetch()
    assert len(hub.file_requests("model.safetensors")) == 2
    assert_complete(settings, published)


def test_more_bytes_than_the_manifest_says_are_refused(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings
) -> None:
    hub.files["config.json"] += b"trailing"
    with pytest.raises(DownloadError, match=r"config\.json: more bytes than the Manifest"):
        fetch()
    assert not settings.model_dir.exists()


def test_redirect_is_refused(fetch: Callable[[], object], hub: FakeHub) -> None:
    hub.redirect_to = "https://blob.example.net:8443/models/model.safetensors?sv=1&sig=SECRET"

    with pytest.raises(
        DownloadError, match=r"302 with a redirect to https://blob\.example\.net:8443;"
    ) as error:
        fetch()

    assert [r.url.host for r in hub.requests] == ["hub.example.com"]
    assert "SECRET" not in str(error.value)  # a signed access key never reaches the logs
    assert "/models/" not in str(error.value)


@pytest.mark.parametrize(
    ("location", "shown"),
    [("/elsewhere", "an address without a host"), ("http://[::1", "an unreadable address")],
)
def test_odd_redirect_targets_are_described(
    fetch: Callable[[], object], hub: FakeHub, location: str, shown: str
) -> None:
    hub.redirect_to = location
    with pytest.raises(DownloadError, match=f"redirect to {re.escape(shown)};"):
        fetch()


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "refused the Customer Token"),
        (403, "may not download demo-model/v1"),
        (404, r"Manifest: not found on the Model Hub for demo-model/v1 \(404\)"),
        (418, "unexpected answer 418"),
    ],
)
def test_client_errors_stop_without_retry(
    fetch: Callable[[], object],
    hub: FakeHub,
    sleeps: list[float],
    status: int,
    message: str,
) -> None:
    hub.statuses = [status]
    with pytest.raises(DownloadError, match=message):
        fetch()
    assert sleeps == []


def test_missing_file_on_hub(fetch: Callable[[], object], hub: FakeHub) -> None:
    del hub.files["config.json"]
    with pytest.raises(DownloadError, match=r"config.json: not found on the Model Hub"):
        fetch()


def _edit_manifest(hub: FakeHub, **changes: object) -> None:
    manifest = json.loads(hub.manifest_bytes)
    manifest.update(changes)
    hub.manifest_bytes = json.dumps(manifest).encode()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"files": [{"path": "pytorch_model.bin", "size": 1, "sha256": "0" * 64}]},
            r"(?s)unusable Manifest.*file type not allowed",
        ),
        (
            {"files": [{"path": "../../etc/passwd.json", "size": 1, "sha256": "0" * 64}]},
            r"(?s)unusable Manifest.*invalid file path",
        ),
        (
            {"files": [{"path": "config.json", "size": 1, "sha256": "0" * 64}]},
            r"(?s)unusable Manifest.*no .safetensors weights",
        ),
        (
            {"files": [{"path": "manifest.json", "size": 1, "sha256": "0" * 64}]},
            r"(?s)unusable Manifest.*lists manifest\.json as a model file",
        ),
        ({"version": "v2"}, "asked for demo-model/v1, the Manifest is for demo-model/v2"),
    ],
)
def test_bad_manifest_is_refused_before_downloading(
    fetch: Callable[[], object],
    hub: FakeHub,
    settings: Settings,
    changes: dict[str, object],
    message: str,
) -> None:
    _edit_manifest(hub, **changes)
    with pytest.raises(DownloadError, match=message):
        fetch()
    assert len(hub.requests) == 1  # only the Manifest
    assert not settings.model_dir.exists()


def test_manifest_listing_a_path_twice_is_refused(
    fetch: Callable[[], object], hub: FakeHub
) -> None:
    manifest = json.loads(hub.manifest_bytes)
    first = manifest["files"][0]
    manifest["files"].append({**first, "sha256": "f" * 64})
    hub.manifest_bytes = json.dumps(manifest).encode()

    with pytest.raises(DownloadError, match=r"(?s)lists a path more than once: config\.json"):
        fetch()


def test_not_enough_disk_space(
    fetch: Callable[[], object], hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = shutil.disk_usage("/")._replace(free=100)
    monkeypatch.setattr(download.shutil, "disk_usage", lambda _path: usage)

    with pytest.raises(DownloadError, match=r"not enough disk space .* 0\.00 GB free"):
        fetch()

    assert len(hub.requests) == 1


def test_broken_model_folder_is_reported_not_deleted(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings
) -> None:
    settings.model_dir.mkdir(parents=True)
    (settings.model_dir / "notes.txt").write_text("copied by hand")

    with pytest.raises(DownloadError, match=r"not a complete Model Version .* remove it"):
        fetch()

    assert (settings.model_dir / "notes.txt").exists()
    assert hub.requests == []


def test_folder_with_another_model_version_is_reported(
    fetch: Callable[[], object], settings: Settings, published: Path
) -> None:
    shutil.copytree(published, settings.model_dir)
    write_manifest(settings.model_dir, version="v0")

    with pytest.raises(DownloadError, match="holds demo-model/v0, expected demo-model/v1"):
        fetch()


def test_customer_token_is_never_logged(
    hub: FakeHub, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    hub.statuses = [503]
    with caplog.at_level(logging.DEBUG):
        fetch_model(settings, transport=hub.transport, sleep=lambda _seconds: None)
    other = settings.model_copy(
        update={"model_version": "v9", "model_dir": settings.models_dir / "demo-model" / "v9"}
    )
    hub.statuses = [401]
    with caplog.at_level(logging.DEBUG), pytest.raises(DownloadError) as error:
        fetch_model(other, transport=hub.transport)

    assert "downloaded, every sha256 matches" in caplog.text
    assert HUB_TOKEN not in caplog.text
    assert HUB_TOKEN not in str(error.value)


# --- Two containers sharing one volume ------------------------------------------------


def test_waits_for_another_download_then_uses_its_result(
    hub: FakeHub, settings: Settings, published: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings.model_dir.parent.mkdir(parents=True)
    lock = (settings.model_dir.parent / ".v1.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # "the other container" holds the lock
    result: list[object] = []

    with caplog.at_level(logging.INFO, "inference_server"):
        waiter = threading.Thread(
            target=lambda: result.append(fetch_model(settings, transport=hub.transport))
        )
        waiter.start()
        deadline = time.monotonic() + 5
        while "waiting for it" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        shutil.copytree(published, settings.model_dir)  # the other container finishes
        lock.close()  # and releases the lock
        waiter.join(5)

    assert len(result) == 1
    assert "downloaded by another process" in caplog.text
    assert hub.requests == []


# --- Settings for the download --------------------------------------------------------


def test_missing_download_settings_are_named() -> None:
    with pytest.raises(DownloadError) as error:
        hub_source(Settings(api_key=API_KEY))
    assert str(error.value) == (
        "to download the model, set INFERENCE_HUB_URL, INFERENCE_MODEL_NAME, "
        "INFERENCE_MODEL_VERSION, INFERENCE_HUB_TOKEN or INFERENCE_HUB_TOKEN_FILE"
    )


def _token_file_settings(path: Path) -> Settings:
    return Settings(
        api_key=API_KEY,
        hub_url=HUB_URL,
        hub_token_file=path,
        model_name="demo-model",
        model_version="v1",
    )


def test_customer_token_from_file(tmp_path: Path) -> None:
    (tmp_path / "hub_token").write_text(HUB_TOKEN + "\n")
    source = hub_source(_token_file_settings(tmp_path / "hub_token"))
    assert source.token == SecretStr(HUB_TOKEN)
    assert source.manifest_url == f"{HUB_URL}/v1/models/demo-model/v1/manifest"


def test_empty_customer_token_is_reported_as_missing() -> None:
    settings = Settings(
        api_key=API_KEY, hub_url=HUB_URL, hub_token="", model_name="m", model_version="v1"
    )
    with pytest.raises(
        DownloadError, match=r"set INFERENCE_HUB_TOKEN or INFERENCE_HUB_TOKEN_FILE$"
    ):
        hub_source(settings)


def test_unreadable_or_empty_token_file(tmp_path: Path) -> None:
    with pytest.raises(DownloadError, match="cannot read INFERENCE_HUB_TOKEN_FILE"):
        hub_source(_token_file_settings(tmp_path / "missing"))
    (tmp_path / "empty").write_text("\n")
    with pytest.raises(DownloadError, match="is empty"):
        hub_source(_token_file_settings(tmp_path / "empty"))


def test_manifest_on_disk_is_the_hubs_bytes(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings
) -> None:
    fetch()
    on_disk = (settings.model_dir / "manifest.json").read_bytes()
    assert hashlib.sha256(on_disk).digest() == hashlib.sha256(hub.manifest_bytes).digest()


# --- The volume -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            OSError(errno.ENOSPC, "No space left on device", "/models/x/.v1.partial/w"),
            r"disk full while writing /models/x/\.v1\.partial/w: free space .* resumes",
        ),
        (
            PermissionError(errno.EACCES, "Permission denied", "/models/x"),
            r"cannot write to /models/x: Permission denied; .* writable .*uid 10001",
        ),
        (OSError(errno.EROFS, "Read-only file system"), r"cannot write to .*: Read-only file"),
    ],
    ids=["disk-full", "permission", "read-only-without-filename"],
)
def test_volume_errors_need_a_person(
    fetch: Callable[[], object],
    monkeypatch: pytest.MonkeyPatch,
    error: OSError,
    message: str,
) -> None:
    def fail(*_args: object) -> None:
        raise error

    monkeypatch.setattr(download, "_download", fail)
    with pytest.raises(DownloadError, match=message) as raised:
        fetch()
    assert raised.value.exit_code == 5


def test_broken_compressed_response_is_retried(
    fetch: Callable[[], object], hub: FakeHub, settings: Settings, published: Path
) -> None:
    hub.bad_encoding_once.add("config.json")
    fetch()
    assert len(hub.file_requests("config.json")) == 2
    assert_complete(settings, published)
