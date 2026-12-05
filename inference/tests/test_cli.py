import json
from pathlib import Path

import pytest

from inference_server import cli
from tests.conftest import API_KEY
from tests.fake_hub import HUB_TOKEN, HUB_URL, FakeHub


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    """Capture uvicorn.run instead of starting a real server."""
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        cli.uvicorn, "run", lambda app, **kwargs: calls.append({"app": app, **kwargs})
    )
    return calls


def test_openapi_needs_no_settings(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["openapi"]) == 0
    spec = json.loads(capsys.readouterr().out)
    assert "/v1/model/classifier" in spec["paths"]


def test_serve_without_api_key_refuses_to_start(
    capsys: pytest.CaptureFixture[str], served: list[dict[str, object]]
) -> None:
    assert cli.main(["serve"]) == 1
    err = capsys.readouterr().err
    assert "INFERENCE_API_KEY: Field required" in err
    assert ".env: not found; see .env.example" in err
    assert served == []


def test_serve_reads_another_env_file(
    tmp_path: Path, fake_model_dir: Path, served: list[dict[str, object]]
) -> None:
    env_file = tmp_path / "elsewhere" / "inference.env"
    env_file.parent.mkdir()
    env_file.write_text(f"INFERENCE_API_KEY={API_KEY}\nINFERENCE_MODEL_DIR={fake_model_dir}\n")

    assert cli.main(["serve", "--env-file", str(env_file)]) == 0
    assert len(served) == 1


def test_found_env_file_with_bad_values_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], served: list[dict[str, object]]
) -> None:
    (tmp_path / ".env").write_text("INFERENCE_API_KEY=short\n")
    assert cli.main(["serve"]) == 1
    err = capsys.readouterr().err
    assert "INFERENCE_API_KEY: Value error, must be at least 32 characters" in err
    assert ".env: found" in err


def test_serve_with_broken_model_folder_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    served: list[dict[str, object]],
) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    assert cli.main(["serve", "--model-dir", str(tmp_path)]) == 1
    assert "not a Model Version folder" in capsys.readouterr().err
    assert served == []


def test_serve(
    monkeypatch: pytest.MonkeyPatch, fake_model_dir: Path, served: list[dict[str, object]]
) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv("INFERENCE_MODEL_DIR", str(fake_model_dir))

    assert cli.main(["serve", "--host", "0.0.0.0", "--port", "9000"]) == 0

    [call] = served
    assert (call["host"], call["port"]) == ("0.0.0.0", 9000)


def test_serve_from_another_directory_with_relative_model_dir_in_env_file(
    tmp_path: Path, fake_model_dir: Path, served: list[dict[str, object]]
) -> None:
    """inference-server serve --env-file inference/.env, started from the repo root."""
    env_dir = fake_model_dir.parents[2] / "inference"  # sibling of models/
    env_dir.mkdir()
    (env_dir / ".env").write_text(
        f"INFERENCE_API_KEY={API_KEY}\nINFERENCE_MODEL_DIR=../models/demo-model/v1\n"
    )
    elsewhere = tmp_path / "somewhere-else"
    elsewhere.mkdir()

    import os

    os.chdir(elsewhere)  # clean_env's monkeypatch.chdir restores the directory
    assert cli.main(["serve", "--env-file", str(env_dir / ".env")]) == 0
    assert len(served) == 1


# --- Downloading the model on first start -------------------------------------------------


@pytest.fixture
def hub_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_model_dir: Path) -> FakeHub:
    """Settings for a download from the fake Model Hub serving fake_model_dir."""
    from functools import partial

    from inference_server import download

    hub = FakeHub(fake_model_dir)
    fetch = partial(download.fetch_model, transport=hub.transport, sleep=lambda _seconds: None)
    monkeypatch.setattr(cli, "fetch_model", fetch)
    for name, value in {
        "API_KEY": API_KEY,
        "HUB_URL": HUB_URL,
        "HUB_TOKEN": HUB_TOKEN,
        "MODEL_NAME": "demo-model",
        "MODEL_VERSION": "v1",
        "MODELS_DIR": str(tmp_path / "volume"),
    }.items():
        monkeypatch.setenv(f"INFERENCE_{name}", value)
    return hub


def test_fetch_downloads_and_does_not_serve(
    hub_env: FakeHub, tmp_path: Path, served: list[dict[str, object]]
) -> None:
    assert cli.main(["fetch"]) == 0
    assert (tmp_path / "volume" / "demo-model" / "v1" / "manifest.json").is_file()
    assert served == []


def test_serve_fetch_downloads_then_serves(
    hub_env: FakeHub, served: list[dict[str, object]]
) -> None:
    assert cli.main(["serve", "--fetch"]) == 0
    assert len(served) == 1
    assert hub_env.requests  # it did download


def test_download_needing_a_person_exits_with_5(
    hub_env: FakeHub, capsys: pytest.CaptureFixture[str], served: list[dict[str, object]]
) -> None:
    hub_env.statuses = [401]
    assert cli.main(["serve", "--fetch"]) == 5
    assert "error: download failed: the Model Hub refused the Customer Token" in (
        capsys.readouterr().err
    )
    assert served == []


def test_download_worth_retrying_exits_with_4(
    hub_env: FakeHub, capsys: pytest.CaptureFixture[str], served: list[dict[str, object]]
) -> None:
    from inference_server import download

    hub_env.statuses = [503] * download.ATTEMPTS
    assert cli.main(["fetch"]) == 4
    assert "gave up after 5 attempts" in capsys.readouterr().err
    assert served == []


@pytest.fixture
def follow_env(
    hub_env: FakeHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_model_dir: Path
) -> FakeHub:
    """Like hub_env, but without INFERENCE_MODEL_VERSION: follow the Assigned Version."""
    from functools import partial

    from inference_server import updater

    monkeypatch.delenv("INFERENCE_MODEL_VERSION")
    hub_env.assigned = "v1"
    resolve = partial(
        updater.resolve_version, transport=hub_env.transport, sleep=lambda _seconds: None
    )
    monkeypatch.setattr(cli, "resolve_version", resolve)
    return hub_env


def test_fetch_downloads_the_assigned_version(follow_env: FakeHub, tmp_path: Path) -> None:
    assert cli.main(["fetch"]) == 0
    root = tmp_path / "volume" / "demo-model"
    assert (root / "v1" / "manifest.json").is_file()
    assert json.loads((root / ".current").read_text())["version"] == "v1"
    assert follow_env.requests[0].url.path == "/v1/models/demo-model/assigned"


def test_serve_fetch_serves_the_assigned_version_and_updates(
    follow_env: FakeHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    served: list[dict[str, object]],
) -> None:
    from inference_server import api

    created: list[object] = []
    monkeypatch.setattr(api, "create_app", lambda settings: created.append(settings) or "app")

    assert cli.main(["serve", "--fetch"]) == 0

    (settings,) = created
    assert settings.model_dir == tmp_path / "volume" / "demo-model" / "v1"  # type: ignore[attr-defined]
    assert settings.follows_assignment  # type: ignore[attr-defined]
    assert served[0]["app"] == "app"


def test_serve_without_fetch_and_no_model_on_the_volume(
    follow_env: FakeHub, capsys: pytest.CaptureFixture[str], served: list[dict[str, object]]
) -> None:
    assert cli.main(["serve"]) == 5
    assert "start with --fetch" in capsys.readouterr().err
    assert follow_env.requests == []
    assert served == []


def test_fetch_without_api_key_reports_settings(
    capsys: pytest.CaptureFixture[str], served: list[dict[str, object]]
) -> None:
    assert cli.main(["fetch"]) == 1
    assert "INFERENCE_API_KEY: Field required" in capsys.readouterr().err


def test_download_stops_at_once_on_sigterm(
    hub_env: FakeHub, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import signal

    installed: dict[int, object] = {}
    monkeypatch.setattr(cli.signal, "signal", lambda sig, handler: installed.update({sig: handler}))

    assert cli.main(["fetch"]) == 0
    handler = installed[signal.SIGTERM]
    assert handler is cli._exit_on_signal

    with caplog.at_level("WARNING", "inference_server"), pytest.raises(SystemExit) as stop:
        cli._exit_on_signal(signal.SIGTERM, None)
    assert stop.value.code == 128 + signal.SIGTERM
    assert "stopped by signal 15 during the download; the next start resumes it" in caplog.text


def test_serve_passes_our_log_format_to_uvicorn(
    monkeypatch: pytest.MonkeyPatch, fake_model_dir: Path, served: list[dict[str, object]]
) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv("INFERENCE_MODEL_DIR", str(fake_model_dir))
    monkeypatch.setenv("INFERENCE_LOG_LEVEL", "warning")

    assert cli.main(["serve"]) == 0

    config = served[0]["log_config"]
    assert config["loggers"]["uvicorn.access"]["level"] == "WARNING"  # type: ignore[index]
