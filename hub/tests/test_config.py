from pathlib import Path

import pytest
from pydantic import ValidationError

from model_hub.config import Settings


def test_settings_from_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MODEL_HUB_STORAGE_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("MODEL_HUB_TOKENS_FILE", str(tmp_path / "tokens.json"))
    monkeypatch.setenv("MODEL_HUB_CHUNK_SIZE", "4096")

    settings = Settings()

    assert settings.storage_dir == tmp_path / "models"
    assert settings.tokens_file == tmp_path / "tokens.json"
    assert settings.chunk_size == 4096


def test_storage_backend_defaults_to_local() -> None:
    assert Settings().storage_backend == "local"


def test_unknown_storage_backend_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODEL_HUB_STORAGE_BACKEND", "s3")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_from_dotenv_in_current_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("MODEL_HUB_CHUNK_SIZE=2048\nMODEL_HUB_LOG_LEVEL=debug\n")
    monkeypatch.delenv("MODEL_HUB_CHUNK_SIZE", raising=False)

    settings = Settings()

    assert settings.chunk_size == 2048
    assert settings.log_level == "DEBUG"


def test_environment_variable_wins_over_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("MODEL_HUB_CHUNK_SIZE=2048\n")
    monkeypatch.setenv("MODEL_HUB_CHUNK_SIZE", "4096")

    assert Settings().chunk_size == 4096


def test_dotenv_ignores_unrelated_keys(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("INFERENCE_API_KEY=x\nHUB_PORT=9\nOTHER=1\n")

    assert Settings().chunk_size == 1024 * 1024
