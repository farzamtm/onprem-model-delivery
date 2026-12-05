import json
from pathlib import Path

import pytest

from model_hub import cli
from model_hub.assignments import AssignmentStore
from model_hub.storage import LocalStorage
from model_hub.tokens import TokenStore


@pytest.fixture
def paths(tmp_path: Path) -> list[str]:
    return ["--storage-dir", str(tmp_path / "store"), "--tokens-file", str(tmp_path / "t.json")]


def test_publish(paths: list[str], model_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main([*paths, "publish", str(model_dir), "--model", "demo-model", "--version", "v1"])

    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["model"] == "demo-model"
    assert summary["version"] == "v1"
    assert summary["files"] == 3
    assert LocalStorage(Path(paths[1])).list_versions("demo-model") == ["v1"]


def test_publish_twice_fails(
    paths: list[str], model_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [*paths, "publish", str(model_dir), "--model", "demo-model", "--version", "v1"]
    assert cli.main(args) == 0
    assert cli.main(args) == 1
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("setup", "model", "message"),
    [
        (lambda d: (d / "pytorch_model.bin").write_bytes(b"x"), "demo-model", "not allowed"),
        (lambda d: None, "../evil", "invalid model name"),
    ],
)
def test_publish_rejects_bad_input(
    paths: list[str],
    model_dir: Path,
    capsys: pytest.CaptureFixture[str],
    setup: object,
    model: str,
    message: str,
) -> None:
    setup(model_dir)  # type: ignore[operator]
    code = cli.main([*paths, "publish", str(model_dir), "--model", model, "--version", "v1"])
    assert code == 1
    assert message in capsys.readouterr().err


def test_publish_missing_folder(
    paths: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main([*paths, "publish", str(tmp_path / "nope"), "--model", "m", "--version", "v1"])
    assert code == 1
    assert "not a directory" in capsys.readouterr().err


def test_token_lifecycle(paths: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([*paths, "token", "add", "--customer", "acme", "--models", "a, b"]) == 0
    out = capsys.readouterr()
    token = out.out.strip().splitlines()[-1]
    assert "will not be shown again" in out.err
    store = TokenStore(Path(paths[3]))
    record = store.authenticate(token)
    assert record is not None
    assert record.models == ["a", "b"]

    assert cli.main([*paths, "token", "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed[0]["id"] == record.id
    assert token not in json.dumps(listed)

    assert cli.main([*paths, "token", "revoke", record.id]) == 0
    assert f"revoked {record.id}" in capsys.readouterr().out
    assert store.authenticate(token) is None


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["token", "revoke", "tok_missing"], "tok_missing"),
        (["token", "add", "--customer", "acme", "--models", " , "], "at least one model"),
    ],
)
def test_token_errors(
    paths: list[str], capsys: pytest.CaptureFixture[str], args: list[str], message: str
) -> None:
    assert cli.main([*paths, *args]) == 1
    assert message in capsys.readouterr().err


def test_paths_default_to_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MODEL_HUB_TOKENS_FILE", str(tmp_path / "env-tokens.json"))
    assert cli.main(["token", "add", "--customer", "acme", "--models", "*"]) == 0
    assert (tmp_path / "env-tokens.json").exists()


def test_serve(paths: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, object] = {}

    def fake_run(app: object, host: str, port: int, log_config: dict[str, object]) -> None:
        calls.update(app=app, host=host, port=port, log_config=log_config)

    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    assert cli.main([*paths, "serve", "--host", "0.0.0.0", "--port", "9000"]) == 0

    assert calls["host"] == "0.0.0.0"
    assert calls["port"] == 9000
    assert "uvicorn.access" in calls["log_config"]["loggers"]  # type: ignore[index]
    assert calls["app"].state.settings.storage_dir == Path(paths[1])  # type: ignore[attr-defined]


def test_missing_command_shows_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2
    assert "usage: model-hub" in capsys.readouterr().err


def test_file_system_errors_are_reported_cleanly(
    paths: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def read_only(*_args: object, **_kwargs: object) -> None:
        raise OSError(30, "Read-only file system", "/data/tokens/tokens.json")

    monkeypatch.setattr(cli.TokenStore, "add", read_only)
    assert cli.main([*paths, "token", "add", "--customer", "acme", "--models", "m"]) == 1
    assert capsys.readouterr().err == "error: Read-only file system: /data/tokens/tokens.json\n"

    def no_details(*_args: object, **_kwargs: object) -> None:
        raise OSError("something odd")

    monkeypatch.setattr(cli.TokenStore, "add", no_details)
    assert cli.main([*paths, "token", "add", "--customer", "acme", "--models", "m"]) == 1
    assert capsys.readouterr().err == "error: something odd\n"


def test_cli_refuses_to_overwrite_a_broken_tokens_file(
    paths: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    tokens_file = Path(paths[3])
    tokens_file.parent.mkdir(parents=True, exist_ok=True)
    tokens_file.write_text("not json")
    assert cli.main([*paths, "token", "add", "--customer", "acme", "--models", "m"]) == 1
    assert "is invalid" in capsys.readouterr().err
    assert tokens_file.read_text() == "not json"


# --- Assigned Versions ------------------------------------------------------------------


@pytest.fixture
def hub(paths: list[str], tmp_path: Path, model_dir: Path) -> list[str]:
    """CLI paths with demo-model v1 and v2 published and an assignments file in tmp_path."""
    args = [*paths, "--assignments-file", str(tmp_path / "a.json")]
    for version in ("v1", "v2"):
        assert (
            cli.main(
                [*args, "publish", str(model_dir), "--model", "demo-model", "--version", version]
            )
            == 0
        )
    return args


def _assign(hub: list[str], version: str, customer: str = "acme") -> int:
    return cli.main(
        [*hub, "assign", "--customer", customer, "--model", "demo-model", "--version", version]
    )


def test_assignment_lifecycle(
    hub: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([*hub, "token", "add", "--customer", "acme", "--models", "demo-model"]) == 0
    capsys.readouterr()

    assert _assign(hub, "v1") == 0
    out = capsys.readouterr()
    assert out.out == "assigned demo-model v1 to acme (was: none)\n"
    assert out.err == ""

    assert _assign(hub, "v2") == 0
    assert capsys.readouterr().out == "assigned demo-model v2 to acme (was: v1)\n"

    assert cli.main([*hub, "assignments", "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [(a["customer"], a["model"], a["version"]) for a in listed] == [
        ("acme", "demo-model", "v2")
    ]
    assert AssignmentStore(tmp_path / "a.json").get("acme", "demo-model") is not None

    assert cli.main([*hub, "unassign", "--customer", "acme", "--model", "demo-model"]) == 0
    assert capsys.readouterr().out == "unassigned demo-model v2 from acme\n"
    assert cli.main([*hub, "unassign", "--customer", "acme", "--model", "demo-model"]) == 1
    assert "no Model Version of demo-model is assigned to acme" in capsys.readouterr().err


def test_assign_refuses_an_unpublished_version(
    hub: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _assign(hub, "v9") == 1
    assert "error: Model Version demo-model/v9 is not published" in capsys.readouterr().err
    assert not (tmp_path / "a.json").exists()


def test_assign_rejects_invalid_names(hub: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert _assign(hub, "v1", customer="../acme") == 1
    assert "invalid customer" in capsys.readouterr().err


@pytest.mark.parametrize(
    "token_models",
    [None, "other-model", "revoked", "other-customer"],
)
def test_assign_warns_when_no_token_allows_the_model(
    hub: list[str], capsys: pytest.CaptureFixture[str], token_models: str | None
) -> None:
    store = TokenStore(Path(hub[3]))
    if token_models == "other-model":
        store.add("acme", ["other-model"])
    elif token_models == "revoked":
        store.revoke(store.add("acme", ["*"])[0].id)
    elif token_models == "other-customer":
        store.add("globex", ["demo-model"])

    assert _assign(hub, "v1") == 0
    out = capsys.readouterr()
    assert out.out == "assigned demo-model v1 to acme (was: none)\n"
    assert out.err == (
        "warning: no active token of acme may download demo-model; "
        "the assignment has no effect until one does\n"
    )


def test_assign_refuses_to_overwrite_a_broken_assignments_file(
    hub: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "a.json").write_text("not json")
    assert _assign(hub, "v1") == 1
    assert "assignments file" in capsys.readouterr().err
    assert (tmp_path / "a.json").read_text() == "not json"


def test_assign_with_a_broken_tokens_file_assigns_nothing(
    hub: list[str], paths: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Path(paths[3]).write_text("not json")  # the tokens file
    assert _assign(hub, "v1") == 1
    assert "tokens file" in capsys.readouterr().err
    assert not (tmp_path / "a.json").exists()  # the operator sees an error, and nothing changed


def test_env_file_option_sets_the_paths(
    tmp_path: Path, model_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file = tmp_path / "hub.env"
    env_file.write_text(f"MODEL_HUB_STORAGE_DIR={tmp_path / 'from-env'}\n")

    given = ["--env-file", str(env_file), "--tokens-file", str(tmp_path / "t.json")]

    code = cli.main([*given, "publish", str(model_dir), "--model", "demo-model", "--version", "v1"])

    assert code == 0
    capsys.readouterr()
    assert LocalStorage(tmp_path / "from-env").list_versions("demo-model") == ["v1"]


def test_missing_env_file_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["--env-file", str(tmp_path / "nope.env"), "token", "list"])

    assert code == 1
    assert "settings file not found" in capsys.readouterr().err
