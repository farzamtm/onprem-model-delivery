"""Server settings, from INFERENCE_* environment variables or a .env file.

The .env file is looked for in the current directory; `inference-server serve
--env-file PATH` reads another one. Environment variables win over the file.

A relative INFERENCE_MODEL_DIR or INFERENCE_MODELS_DIR written in the .env file counts
from the folder of that file, so `--env-file inference/.env` works from any directory.
Relative paths from environment variables or --model-dir count from the current
directory.

Model folder: INFERENCE_MODEL_DIR names it directly. Without it, and with
INFERENCE_MODEL_NAME and INFERENCE_MODEL_VERSION set, it is
INFERENCE_MODELS_DIR/<name>/<version>, the layout the download step (Stage 3) fills.
With INFERENCE_HUB_URL and INFERENCE_MODEL_NAME set but neither INFERENCE_MODEL_DIR nor
INFERENCE_MODEL_VERSION, the server follows the Assigned Version the Model Hub names
for this customer, and updates to it without downtime (updater.py, Stage 3.5).
"""

import os
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from inference_server.manifest import check_name

MIN_API_KEY_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INFERENCE_", env_file=".env", extra="ignore")

    # Required: there is no default, so the server refuses to start without a key.
    # Generate one with: python -c "import secrets; print(secrets.token_urlsafe(32))"
    api_key: SecretStr
    # Folder of one Model Version as published on the Model Hub (manifest.json + files).
    # Unless set explicitly, derived from models_dir, model_name and model_version.
    model_dir: Path = Path("./models/current")
    # Parent folder of all downloaded Model Versions: <models_dir>/<name>/<version>.
    models_dir: Path = Path("./models")

    # Which Model Version to serve, and to download if it's missing (Stage 3). Without a
    # version, the server follows the customer's Assigned Version on the Model Hub.
    model_name: str | None = None
    model_version: str | None = None
    # How often to ask the Model Hub for the Assigned Version (when following it).
    update_interval_seconds: float = Field(default=300.0, ge=1)
    # After switching, delete Model Versions other than the new and the replaced one.
    delete_old_versions: bool = True

    # The Model Hub to download from: the one domain the customer's firewall allows.
    hub_url: str | None = None
    # The Customer Token, directly or as a file (e.g. a Docker secret). Never logged.
    hub_token: SecretStr | None = None
    hub_token_file: Path | None = None
    # Plain http only for a local Model Hub in development; production needs https.
    hub_allow_http: bool = False

    # Request limits, so one request can't use up the server's memory or CPU.
    max_texts: int = Field(default=16, ge=1)
    max_text_chars: int = Field(default=2000, ge=1)
    max_labels: int = Field(default=10, ge=1)
    max_label_chars: int = Field(default=100, ge=1)
    # Limits for /v1/model/generative (a language model as the Model Version).
    max_messages: int = Field(default=16, ge=1)
    max_message_chars: int = Field(default=4000, ge=1)
    max_new_tokens: int = Field(default=256, ge=1, le=4096)
    # How long a request may wait while the model is busy; then 503.
    busy_timeout_seconds: float = Field(default=30.0, gt=0)

    # Interactive API docs (/docs, /redoc, /openapi.json); off unless asked for.
    api_docs: bool = False

    # DEBUG, INFO, WARNING or ERROR; also for uvicorn's server and access log.
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("api_key")
    @classmethod
    def _long_enough(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_API_KEY_LENGTH:
            raise ValueError(f"must be at least {MIN_API_KEY_LENGTH} characters")
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_case_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("model_name", "model_version")
    @classmethod
    def _valid_name(cls, value: str | None) -> str | None:
        return None if value is None else check_name(value)

    @field_validator("hub_token", "hub_token_file", "model_version", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        """INFERENCE_HUB_TOKEN= (empty) counts as not set, so the error names it as missing."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("hub_url")
    @classmethod
    def _valid_hub_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = urlsplit(value)
        if url.scheme not in ("https", "http") or not url.hostname:
            raise ValueError(
                "must be a URL like https://models.example.com "
                "(http:// only with INFERENCE_HUB_ALLOW_HTTP=true)"
            )
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("must not contain credentials, a query or a fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def _http_only_when_allowed(self) -> Self:
        if self.hub_url and self.hub_url.startswith("http://") and not self.hub_allow_http:
            raise ValueError(
                "INFERENCE_HUB_URL must use https; plain http is only allowed with "
                "INFERENCE_HUB_ALLOW_HTTP=true (local development)"
            )
        return self

    # Decided once from the given settings: assigning model_dir later doesn't change it.
    _follows_assignment: bool = PrivateAttr(default=False)

    @property
    def follows_assignment(self) -> bool:
        """True if the Model Hub decides the Model Version: no folder or version is pinned."""
        return self._follows_assignment

    @model_validator(mode="after")
    def _model_dir_from_name_and_version(self) -> Self:
        self._follows_assignment = (
            self.model_version is None
            and "model_dir" not in self.model_fields_set
            and self.hub_url is not None
            and self.model_name is not None
        )
        if "model_dir" not in self.model_fields_set and self.model_name and self.model_version:
            self.model_dir = self.models_dir / self.model_name / self.model_version
        return self


_PATH_SETTINGS = {"model_dir": "INFERENCE_MODEL_DIR", "models_dir": "INFERENCE_MODELS_DIR"}


def load_settings(env_file: Path = Path(".env"), model_dir: Path | None = None) -> Settings:
    """Settings from the environment and env_file; model_dir (e.g. --model-dir) wins."""
    overrides: dict[str, Path] = _relative_paths_from_file(env_file)
    if model_dir is not None:
        overrides["model_dir"] = model_dir
    return Settings(_env_file=env_file, **overrides)  # type: ignore[call-arg, arg-type]


def _relative_paths_from_file(env_file: Path) -> dict[str, Path]:
    """Relative folder settings written in env_file, counted from that file's folder.

    A setting that is also an environment variable is left alone: the variable wins.
    """
    if not env_file.is_file():
        return {}
    in_file = {key.upper(): value for key, value in dotenv_values(env_file).items()}
    in_environment = {key.upper() for key in os.environ}
    paths: dict[str, Path] = {}
    for field, name in _PATH_SETTINGS.items():
        value = in_file.get(name)
        if value and name not in in_environment and not Path(value).is_absolute():
            paths[field] = env_file.parent / value
    return paths
