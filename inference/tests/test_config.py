from pathlib import Path

import pytest
from pydantic import ValidationError

from inference_server.config import Settings, load_settings
from tests.conftest import API_KEY


def test_api_key_is_required() -> None:
    with pytest.raises(ValidationError, match="api_key"):
        Settings()  # type: ignore[call-arg]


def test_short_api_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", "too-short")
    with pytest.raises(ValidationError, match="must be at least 32 characters"):
        Settings()  # type: ignore[call-arg]


def test_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv("INFERENCE_MODEL_DIR", "/models/x/v1")
    monkeypatch.setenv("INFERENCE_MAX_TEXTS", "4")

    settings = Settings()  # type: ignore[call-arg]

    assert settings.api_key.get_secret_value() == API_KEY
    assert settings.model_dir == Path("/models/x/v1")
    assert settings.max_texts == 4


def test_settings_from_dotenv_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(f"INFERENCE_API_KEY={API_KEY}\nOTHER_TOOL=ignored\n")
    assert Settings().api_key.get_secret_value() == API_KEY  # type: ignore[call-arg]


def test_api_key_is_hidden_in_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    settings = Settings()  # type: ignore[call-arg]
    assert API_KEY not in repr(settings)
    assert API_KEY not in str(settings.model_dump())


# --- Relative INFERENCE_MODEL_DIR ------------------------------------------------------


@pytest.fixture
def env_dir(tmp_path: Path) -> Path:
    """A folder elsewhere holding a .env file; the tests run from tmp_path (clean_env)."""
    folder = tmp_path / "deploy" / "inference"
    folder.mkdir(parents=True)
    return folder


def _write_env(folder: Path, model_dir: str | None) -> Path:
    lines = [f"INFERENCE_API_KEY={API_KEY}"]
    if model_dir is not None:
        lines.append(f"INFERENCE_MODEL_DIR={model_dir}")
    (folder / ".env").write_text("\n".join(lines) + "\n")
    return folder / ".env"


def test_relative_model_dir_in_env_file_counts_from_that_file(env_dir: Path) -> None:
    env_file = _write_env(env_dir, "../models/bart/v1")
    settings = load_settings(env_file)
    assert settings.model_dir == env_dir / "../models/bart/v1"


def test_absolute_model_dir_in_env_file_is_kept(env_dir: Path) -> None:
    assert load_settings(_write_env(env_dir, "/models/bart/v1")).model_dir == Path(
        "/models/bart/v1"
    )


def test_relative_model_dir_from_environment_counts_from_current_directory(
    env_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _write_env(env_dir, "../from-file")
    monkeypatch.setenv("INFERENCE_MODEL_DIR", "models/from-env")
    assert load_settings(env_file).model_dir == Path("models/from-env")


def test_model_dir_override_counts_from_current_directory(env_dir: Path) -> None:
    env_file = _write_env(env_dir, "../from-file")
    assert load_settings(env_file, Path("cli/v1")).model_dir == Path("cli/v1")


def test_default_model_dir_counts_from_current_directory(env_dir: Path) -> None:
    assert load_settings(_write_env(env_dir, None)).model_dir == Path("models/current")


def test_missing_env_file_uses_environment_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    assert load_settings(tmp_path / "missing.env").model_dir == Path("models/current")


# --- Download settings (Stage 3) ---------------------------------------------------------


def test_model_dir_from_name_and_version() -> None:
    settings = Settings(api_key=API_KEY, model_name="bart", model_version="v2")  # type: ignore[arg-type]
    assert settings.model_dir == Path("models/bart/v2")


def test_model_dir_from_environment_name_and_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv("INFERENCE_MODELS_DIR", "/models")
    monkeypatch.setenv("INFERENCE_MODEL_NAME", "bart")
    monkeypatch.setenv("INFERENCE_MODEL_VERSION", "v2")
    assert Settings().model_dir == Path("/models/bart/v2")  # type: ignore[call-arg]


def test_explicit_model_dir_wins_over_name_and_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv("INFERENCE_MODEL_DIR", "/elsewhere")
    monkeypatch.setenv("INFERENCE_MODEL_NAME", "bart")
    monkeypatch.setenv("INFERENCE_MODEL_VERSION", "v2")
    assert Settings().model_dir == Path("/elsewhere")  # type: ignore[call-arg]


def test_relative_models_dir_in_env_file_counts_from_that_file(env_dir: Path) -> None:
    env_file = env_dir / ".env"
    env_file.write_text(
        f"INFERENCE_API_KEY={API_KEY}\nINFERENCE_MODELS_DIR=../volume\n"
        "INFERENCE_MODEL_NAME=bart\nINFERENCE_MODEL_VERSION=v2\n"
    )
    assert load_settings(env_file).model_dir == env_dir / "../volume/bart/v2"


@pytest.mark.parametrize("field", ["model_name", "model_version"])
def test_unsafe_model_names_are_refused(field: str) -> None:
    with pytest.raises(ValidationError, match="invalid name"):
        Settings(api_key=API_KEY, **{field: "../etc"})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("ftp://hub.example.com", "must be a URL like https://"),
        ("hub.example.com", "must be a URL like https://"),
        ("https://user:pw@hub.example.com", "must not contain credentials"),
        ("https://hub.example.com/?token=x", "must not contain credentials, a query"),
        ("http://hub.example.com", "must use https"),
    ],
)
def test_bad_hub_url_is_refused(url: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(api_key=API_KEY, hub_url=url)  # type: ignore[arg-type]


def test_hub_url_is_normalised() -> None:
    settings = Settings(api_key=API_KEY, hub_url="https://hub.example.com/models/")  # type: ignore[arg-type]
    assert settings.hub_url == "https://hub.example.com/models"


def test_plain_http_hub_only_when_allowed() -> None:
    settings = Settings(api_key=API_KEY, hub_url="http://model-hub:8080", hub_allow_http=True)  # type: ignore[arg-type]
    assert settings.hub_url == "http://model-hub:8080"


@pytest.mark.parametrize("field", ["hub_token", "hub_token_file"])
def test_empty_customer_token_settings_count_as_unset(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv(f"INFERENCE_{field.upper()}", " ")
    assert getattr(Settings(), field) is None  # type: ignore[call-arg]


def test_customer_token_is_hidden_in_output() -> None:
    token = "customer-token-" + "t" * 32
    settings = Settings(api_key=API_KEY, hub_token=token)  # type: ignore[arg-type]
    assert token not in repr(settings)
    assert token not in str(settings.model_dump())


# --- Following the Assigned Version (Stage 3.5) ------------------------------------------

_HUB = {"hub_url": "https://hub.example.com", "model_name": "demo-model"}


@pytest.mark.parametrize(
    ("settings", "follows"),
    [
        (_HUB, True),
        ({**_HUB, "model_version": "v1"}, False),  # pinned
        ({**_HUB, "model_dir": "/models/x"}, False),  # a local folder
        ({"model_name": "demo-model"}, False),  # no Model Hub
        ({"hub_url": "https://hub.example.com"}, False),  # no model
    ],
)
def test_follows_the_assigned_version_only_when_nothing_is_pinned(
    settings: dict[str, str], follows: bool
) -> None:
    assert Settings(api_key=API_KEY, **settings).follows_assignment is follows  # type: ignore[arg-type]


def test_empty_model_version_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """compose passes INFERENCE_MODEL_VERSION= when the customer doesn't pin one."""
    monkeypatch.setenv("INFERENCE_MODEL_VERSION", "")
    settings = Settings(api_key=API_KEY, **_HUB)  # type: ignore[arg-type]
    assert settings.model_version is None
    assert settings.follows_assignment


def test_setting_the_model_folder_later_keeps_following() -> None:
    settings = Settings(api_key=API_KEY, **_HUB)  # type: ignore[arg-type]
    settings.model_dir = Path("/models/demo-model/v2")
    assert settings.follows_assignment
    assert settings.model_copy().follows_assignment


def test_update_interval_must_be_at_least_a_second() -> None:
    with pytest.raises(ValidationError, match="update_interval_seconds"):
        Settings(api_key=API_KEY, update_interval_seconds=0)  # type: ignore[arg-type]
