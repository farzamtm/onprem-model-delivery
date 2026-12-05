"""Names, Model Version identifiers and their validation.

Everything that ends up in a storage path goes through here, so a request can
never point outside the Model Version it asks for.
"""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import Field

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
"""A sha256 digest as 64 lowercase hex characters."""


class InvalidNameError(ValueError):
    pass


def validate_name(value: str, kind: str) -> str:
    """Check a name: letters, digits, '.', '_', '-'; not starting with '.'."""
    if not _NAME_RE.fullmatch(value) or ".." in value:
        raise InvalidNameError(f"invalid {kind}: {value!r}")
    return value


def validate_model_name(value: str) -> str:
    return validate_name(value, "model name")


def validate_version(value: str) -> str:
    return validate_name(value, "version")


def is_hidden(name: str) -> bool:
    """Hidden entries (dotfiles, temp folders) are never part of a Model Version."""
    return name.startswith(".")


def validate_file_path(value: str) -> str:
    """Check a relative POSIX file path inside a Model Version."""
    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or path.as_posix() != value
        or any(part in ("", ".", "..") or is_hidden(part) for part in path.parts)
    ):
        raise InvalidNameError(f"invalid file path: {value!r}")
    return value


@dataclass(frozen=True)
class ModelVersion:
    """One published release of a model: model name plus version (see GLOSSARY.md)."""

    model: str
    version: str

    def __post_init__(self) -> None:
        validate_model_name(self.model)
        validate_version(self.version)

    def __str__(self) -> str:
        return f"{self.model}/{self.version}"
