import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from inference_server import updater
from inference_server.config import Settings
from inference_server.download import DownloadError
from inference_server.model import ActiveModel, ModelSlot, Status
from inference_server.updater import Updater, read_pointer, resolve_version
from tests.conftest import API_KEY, FakeClassifier, FakeGenerator, publish, write_manifest
from tests.fake_hub import HUB_TOKEN, HUB_URL, FakeHub


@pytest.fixture
def hub(tmp_path: Path) -> FakeHub:
    hub = FakeHub(*(publish(tmp_path, v) for v in ("v1", "v2", "v3")))
    hub.assigned = "v1"
    return hub


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Follows the Assigned Version: no INFERENCE_MODEL_VERSION, no INFERENCE_MODEL_DIR."""
    return Settings(
        api_key=API_KEY,
        hub_url=HUB_URL,
        hub_token=HUB_TOKEN,
        model_name="demo-model",
        models_dir=tmp_path / "volume",
    )


@pytest.fixture
def root(settings: Settings) -> Path:
    return settings.models_dir / "demo-model"


def no_sleep(_seconds: float) -> None:
    pass


def resolve(settings: Settings, hub: FakeHub, download: bool = True) -> Path:
    return resolve_version(settings, download, transport=hub.transport, sleep=no_sleep)


@pytest.fixture
def make_updater(settings: Settings, hub: FakeHub) -> Callable[..., tuple[Updater, ActiveModel]]:
    """An Updater whose ActiveModel serves v1, downloaded and loaded."""

    def make(loader: Callable[[Path], object] = FakeClassifier, **overrides: object):
        configured = settings.model_copy(update=overrides)
        slot = ModelSlot(resolve(configured, hub), FakeClassifier)
        slot.load()
        active = ActiveModel(slot)
        hub.requests.clear()
        upd = Updater(configured, active, loader, hub.transport, no_sleep)  # type: ignore[arg-type]
        return upd, active

    return make


# --- Startup: which Model Version to serve ----------------------------------------------


def test_first_start_downloads_the_assigned_version(
    settings: Settings, hub: FakeHub, root: Path
) -> None:
    model_dir = resolve(settings, hub)

    assert model_dir == root / "v1"
    assert (model_dir / "manifest.json").is_file()
    assert read_pointer(root) == "v1"
    assert hub.requests[0].url.path == "/v1/models/demo-model/assigned"
    assert set(hub.downloads()) == {"v1/config.json", "v1/model.safetensors"}


def test_restart_serves_the_pointer_version_without_network(
    settings: Settings, hub: FakeHub, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    resolve(settings, hub)
    hub.requests.clear()
    hub.assigned = "v2"  # changed while the server was down: the updater handles it

    with caplog.at_level(logging.INFO, "inference_server"):
        assert resolve(settings, hub, download=False) == root / "v1"

    assert hub.requests == []
    assert "serving model=demo-model/v1" in caplog.text


def test_pointer_to_a_missing_folder_asks_the_hub_again(
    settings: Settings, hub: FakeHub, root: Path
) -> None:
    root.mkdir(parents=True)
    updater.write_pointer(root, "v3")

    assert resolve(settings, hub) == root / "v1"
    assert read_pointer(root) == "v1"


@pytest.mark.parametrize("content", ["not json", '{"version": "../etc"}', '{"other": "v1"}', "[1]"])
def test_unreadable_pointer_is_ignored(
    settings: Settings, hub: FakeHub, root: Path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    root.mkdir(parents=True)
    (root / ".current").write_text(content)

    assert resolve(settings, hub) == root / "v1"
    assert "ignoring unreadable pointer file" in caplog.text


def test_upgrade_from_a_pinned_setup_serves_the_version_on_the_volume(
    settings: Settings, hub: FakeHub, root: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A pinned setup's volume (no pointer file) starts offline, even with nothing assigned yet."""
    for version, created in (("v1", "2026-11-01T00:00:00Z"), ("v2", "2026-11-15T00:00:00Z")):
        folder = root / version
        folder.mkdir(parents=True)
        (folder / "model.safetensors").write_bytes(b"\0" * 8)
        write_manifest(folder, version=version, created_at=created)
    (root / ".v3.partial").mkdir()  # an unfinished download is not a Model Version
    hub.assigned = None

    with caplog.at_level(logging.INFO, "inference_server"):
        assert resolve(settings, hub, download=False) == root / "v2"

    assert hub.requests == []
    assert read_pointer(root) == "v2"
    assert "no pointer file, serving the newest model=demo-model/v2 on the volume" in caplog.text


def test_without_download_and_nothing_on_the_volume_names_fetch(
    settings: Settings, hub: FakeHub
) -> None:
    with pytest.raises(DownloadError, match="start with --fetch"):
        resolve(settings, hub, download=False)
    assert hub.requests == []


def test_nothing_assigned_on_first_start_needs_a_person(settings: Settings, hub: FakeHub) -> None:
    hub.assigned = None
    with pytest.raises(DownloadError, match="no Model Version of demo-model is assigned") as exc:
        resolve(settings, hub)
    assert exc.value.exit_code == 5


# --- Asking for the Assigned Version ---------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"model": "demo-model", "version": "../x"}, "unusable Assigned Version"),
        ({"version": "v1"}, "unusable Assigned Version"),
        ({"model": "other", "version": "v1"}, "got one for other"),
    ],
)
def test_unusable_assignment_is_refused(
    settings: Settings, hub: FakeHub, body: object, message: str
) -> None:
    hub.assigned_body = body
    with pytest.raises(DownloadError, match=message):
        resolve(settings, hub)


def test_assignment_outside_the_token_scope_names_the_model(
    settings: Settings, hub: FakeHub
) -> None:
    hub.statuses = [403]
    with pytest.raises(DownloadError, match=r"may not download demo-model \(403\)"):
        resolve(settings, hub)


# --- Switching ----------------------------------------------------------------------


def test_unchanged_assignment_downloads_nothing(make_updater, hub: FakeHub) -> None:
    upd, active = make_updater()
    slot = active.slot
    upd.check()

    assert active.slot is slot
    assert [r.url.path for r in hub.requests] == ["/v1/models/demo-model/assigned"]


def test_no_assignment_keeps_serving(make_updater, hub: FakeHub) -> None:
    upd, active = make_updater()
    hub.assigned = None
    upd.check()
    assert active.slot.manifest.version == "v1"
    assert hub.downloads() == []


def test_new_assignment_downloads_loads_and_switches(
    make_updater, hub: FakeHub, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    upd, active = make_updater()
    old = active.slot
    hub.assigned = "v2"

    with caplog.at_level(logging.INFO, "inference_server"):
        upd.check()

    assert active.slot.manifest.version == "v2"
    assert active.slot.status is Status.READY
    assert old.status is Status.READY  # requests still holding it can finish
    assert set(hub.downloads()) == {"v2/config.json", "v2/model.safetensors"}
    assert read_pointer(root) == "v2"
    assert (root / "v1").is_dir()  # kept for a quick rollback
    assert "Assigned Version changed model=demo-model from=v1 to=v2" in caplog.text
    assert "switched model=demo-model from=v1 to=v2" in caplog.text
    assert not list(root.glob(".*.load-failed"))


def test_rollback_loads_the_previous_version_without_downloading(
    make_updater, hub: FakeHub, root: Path
) -> None:
    upd, active = make_updater()
    hub.assigned = "v2"
    upd.check()
    hub.requests.clear()

    hub.assigned = "v1"
    upd.check()

    assert active.slot.manifest.version == "v1"
    assert hub.downloads() == []
    assert read_pointer(root) == "v1"


def test_older_versions_are_deleted_but_not_foreign_folders(
    make_updater, hub: FakeHub, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    upd, _active = make_updater()
    (root / "notes").mkdir()  # not a Model Version
    (root / "README.md").write_text("hello")
    stranger = root / "copied"  # a Model Version, but not stored under its own name
    stranger.mkdir()
    (stranger / "model.safetensors").write_bytes(b"\0" * 8)
    write_manifest(stranger, model="demo-model", version="v0")
    hub.assigned = "v2"
    upd.check()
    hub.assigned = "v3"

    with caplog.at_level(logging.INFO, "inference_server"):
        upd.check()

    names = {p.name for p in root.iterdir()}
    assert {"v2", "v3", "notes", "README.md", "copied", ".current"} <= names
    assert "v1" not in names
    assert "deleted old model=demo-model/v1" in caplog.text


def test_deleting_old_versions_can_be_turned_off(make_updater, hub: FakeHub, root: Path) -> None:
    upd, _active = make_updater(delete_old_versions=False)
    hub.assigned = "v2"
    upd.check()
    hub.assigned = "v3"
    upd.check()
    assert {"v1", "v2", "v3"} <= {p.name for p in root.iterdir()}


# --- Failures keep the old version serving -----------------------------------------------


def test_hub_unreachable_keeps_serving(
    make_updater, hub: FakeHub, caplog: pytest.LogCaptureFixture
) -> None:
    upd, active = make_updater()
    hub.fail_paths["/assigned"] = 503

    upd.check()

    assert active.slot.manifest.version == "v1"
    assert "cannot ask the Model Hub for the Assigned Version" in caplog.text
    assert len(hub.requests) == 1  # one attempt per check, no retry loop


def test_interrupted_download_resumes_at_the_next_check(
    make_updater, hub: FakeHub, caplog: pytest.LogCaptureFixture
) -> None:
    upd, active = make_updater()
    hub.assigned = "v2"
    hub.fail_paths["/v2/files/model.safetensors"] = 503

    upd.check()
    assert active.slot.manifest.version == "v1"
    assert "download of model=demo-model/v2 paused" in caplog.text

    hub.fail_paths.clear()
    upd.check()
    assert active.slot.manifest.version == "v2"


def test_refused_download_is_skipped_until_restart(
    make_updater, hub: FakeHub, caplog: pytest.LogCaptureFixture
) -> None:
    upd, active = make_updater()
    hub.assigned = "v9"  # not on the hub: 404

    upd.check()
    assert "not switching to model=demo-model/v9: download failed" in caplog.text
    hub.requests.clear()
    upd.check()

    assert active.slot.manifest.version == "v1"
    assert [r.url.path for r in hub.requests] == ["/v1/models/demo-model/assigned"]


def test_failed_load_keeps_serving_and_is_skipped(
    make_updater, hub: FakeHub, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_model_dir: Path) -> FakeClassifier:
        raise OSError("weights unreadable")

    upd, active = make_updater(loader=broken)
    hub.assigned = "v2"

    upd.check()
    upd.check()

    assert active.slot.manifest.version == "v1"
    assert read_pointer(root) == "v1"
    assert caplog.text.count("failed to load model=demo-model/v2") == 1
    assert "not switching to model=demo-model/v2: loading failed: weights unreadable" in (
        caplog.text
    )
    assert not (root / ".v2.load-failed").exists()  # a caught failure is no crash


def test_load_that_crashed_the_server_is_not_tried_again(
    make_updater, hub: FakeHub, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    loads: list[Path] = []
    upd, active = make_updater(loader=lambda d: loads.append(d) or FakeClassifier())
    root.joinpath(".v2.load-failed").write_text("left by a killed process")
    hub.assigned = "v2"

    upd.check()

    assert loads == []
    assert active.slot.manifest.version == "v1"
    assert "stopped the server (out of memory?)" in caplog.text


def test_stopping_during_a_load_removes_the_marker(make_updater, hub: FakeHub, root: Path) -> None:
    started, release = threading.Event(), threading.Event()

    def slow(model_dir: Path) -> FakeClassifier:
        started.set()
        release.wait(5)
        return FakeClassifier(model_dir)

    upd, active = make_updater(loader=slow)
    hub.assigned = "v2"
    worker = threading.Thread(target=upd.check)
    worker.start()
    assert started.wait(5)
    assert (root / ".v2.load-failed").exists()

    upd.stop()
    assert not (root / ".v2.load-failed").exists()
    release.set()
    worker.join(5)
    assert active.slot.manifest.version == "v1"  # a stopping server doesn't switch
    assert read_pointer(root) == "v1"


def test_stopped_updater_starts_no_load(make_updater, hub: FakeHub, root: Path) -> None:
    loads: list[Path] = []
    upd, active = make_updater(loader=lambda d: loads.append(d) or FakeClassifier())
    hub.assigned = "v2"
    upd.stop()

    upd.check()

    assert loads == []
    assert active.slot.manifest.version == "v1"
    assert not (root / ".v2.load-failed").exists()


def test_version_of_another_kind_is_not_switched_to(
    make_updater, hub: FakeHub, caplog: pytest.LogCaptureFixture
) -> None:
    """A classifier's next version turning out to be a language model would break every
    /v1/model/classifier caller: that is a new model name, not an update (ADR 0007)."""
    upd, active = make_updater(loader=FakeGenerator)
    hub.assigned = "v2"

    upd.check()

    assert active.slot.manifest.version == "v1"
    assert active.slot.task == "classify"
    assert (
        "not switching to model=demo-model/v2: it answers generate requests, the served "
        "version classify" in caplog.text
    )


def test_language_model_versions_switch_like_any_other(
    settings: Settings, hub: FakeHub, root: Path
) -> None:
    slot = ModelSlot(resolve(settings, hub), FakeGenerator)
    slot.load()
    active = ActiveModel(slot)
    upd = Updater(settings, active, FakeGenerator, hub.transport, no_sleep)
    hub.assigned = "v2"

    upd.check()

    assert (active.slot.manifest.version, active.slot.task) == ("v2", "generate")
    assert read_pointer(root) == "v2"


def test_check_never_raises(
    make_updater, hub: FakeHub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def disk_gone(*_args: object) -> None:
        raise OSError("read-only file system")

    upd, active = make_updater()
    monkeypatch.setattr(updater, "write_pointer", disk_gone)
    hub.assigned = "v2"

    upd.check()

    assert "update check failed model=demo-model/v1, still serving it" in caplog.text
    assert active.slot.manifest.version == "v1"  # the volume never names another version


# --- The background thread ------------------------------------------------------------


def test_thread_checks_once_the_model_is_loaded_then_stops(
    make_updater, hub: FakeHub, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(updater, "_WAIT_FOR_LOAD_SECONDS", 0.01)
    upd, active = make_updater()
    loading = ModelSlot(active.slot.model_dir, FakeClassifier)
    active._slot = loading  # as at startup: the first model is still loading
    upd.start()
    time.sleep(0.05)
    assert hub.requests == []

    loading.load()
    deadline = time.monotonic() + 5
    while not hub.requests and time.monotonic() < deadline:
        time.sleep(0.01)
    upd.stop()
    upd._thread.join(5)

    assert hub.requests[0].url.path == "/v1/models/demo-model/assigned"
    assert not upd._thread.is_alive()
