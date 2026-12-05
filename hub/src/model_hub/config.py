"""Hub settings, from MODEL_HUB_* environment variables or a .env file.

The .env file is looked for in the current directory; `model-hub --env-file PATH ...` reads
another one. Environment variables win over the file. Relative paths count from the current
directory. Nothing secret belongs in it: the hub keeps Customer Tokens only as hashes in the
tokens file.
"""

from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MODEL_HUB_", env_file=".env", extra="ignore")

    storage_backend: Literal["local"] = "local"  # Azure Blob is the planned next backend
    storage_dir: Path = Path("./data/models")
    tokens_file: Path = Path("./data/tokens.json")
    # Assigned Versions per customer and model; next to the tokens in Docker (same volume).
    assignments_file: Path = Path("./data/assignments.json")
    chunk_size: int = 1024 * 1024
    # Interactive API docs (/docs, /redoc, /openapi.json). Off by default so the
    # customer-facing hub doesn't advertise its endpoints; compose.yaml turns it on locally.
    api_docs: bool = False
    # DEBUG, INFO, WARNING or ERROR; also for uvicorn's server and access log.
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_case_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value
