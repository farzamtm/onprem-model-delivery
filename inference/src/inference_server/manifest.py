"""Read and check the Manifest of the Model Version in the model folder.

The Manifest format and its rules (names, paths, allowed file types) are the Model
Hub's, see hub/src/model_hub/manifest.py and names.py. They are copied, not shared,
because only the Inference Server reads Manifests from outside (ADR 0003);
tests/test_hub_rules.py fails if the two copies drift apart.

Startup checks every listed file is present with the listed size. The sha256
checksums are checked by the download step (download.py), so a restart doesn't re-hash
gigabytes (ADR 0003).
"""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field, ValidationError, field_validator

MANIFEST_FILENAME = "manifest.json"

# Same allowlist as the Model Hub: only file types that can't run code when loaded.
ALLOWED_SUFFIXES = frozenset({".safetensors", ".json", ".txt", ".model", ".md"})

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def is_manifest_path(path: str) -> bool:
    """True for manifest.json in any letter case (macOS and Windows ignore case)."""
    return path.lower() == MANIFEST_FILENAME


class ModelFolderError(RuntimeError):
    """The model folder doesn't hold a complete, valid Model Version."""


def check_name(value: str) -> str:
    """A model name or version: letters, digits, '.', '_', '-'; not starting with '.'."""
    if not _NAME_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"invalid name: {value!r}")
    return value


def _check_file_path(value: str) -> str:
    """A relative POSIX path inside the Model Version, no hidden or '..' parts."""
    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or path.as_posix() != value
        or any(part in ("", ".", "..") or part.startswith(".") for part in path.parts)
    ):
        raise ValueError(f"invalid file path: {value!r}")
    if path.suffix.lower() not in ALLOWED_SUFFIXES:
        raise ValueError(f"file type not allowed: {value!r}")
    return value


class ManifestFile(BaseModel):
    path: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    _path = field_validator("path")(_check_file_path)


class Manifest(BaseModel):
    model: str
    version: str
    created_at: datetime
    files: list[ManifestFile] = Field(min_length=1)

    _names = field_validator("model", "version")(check_name)

    @field_validator("files")
    @classmethod
    def _each_path_once(cls, files: list[ManifestFile]) -> list[ManifestFile]:
        """Every path once, ignoring letter case, and never manifest.json itself.

        A model file named manifest.json would overwrite the Manifest on download, and
        on macOS and Windows `A.json` and `a.json` are the same file.
        """
        if any(is_manifest_path(f.path) for f in files):
            raise ValueError(f"lists {MANIFEST_FILENAME} as a model file")
        counts = Counter(f.path.lower() for f in files)
        duplicates = sorted(path for path, count in counts.items() if count > 1)
        if duplicates:
            raise ValueError(f"lists a path more than once: {', '.join(duplicates)}")
        return files


def load_manifest(model_dir: Path) -> Manifest:
    """The Manifest of the Model Version in model_dir, after checking its files exist.

    Raises ModelFolderError if the Manifest is missing or invalid (bad names, paths
    or file types), a listed file is missing or has the wrong size, or the Model
    Version has no safetensors weights.
    """
    path = model_dir / MANIFEST_FILENAME
    try:
        return _load_manifest(model_dir, path)
    except FileNotFoundError as exc:
        raise ModelFolderError(f"{path} not found: not a Model Version folder") from exc
    except OSError as exc:  # e.g. no read permission on the volume
        raise ModelFolderError(f"cannot read {exc.filename or path}: {exc.strerror}") from exc


def _load_manifest(model_dir: Path, path: Path) -> Manifest:
    try:
        manifest = Manifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise ModelFolderError(f"{path} is not a valid Manifest: {exc}") from exc

    root = model_dir.resolve()
    for entry in manifest.files:
        file = (model_dir / entry.path).resolve()
        if not file.is_relative_to(root):  # e.g. a symlink pointing elsewhere
            raise ModelFolderError(f"{entry.path}: points outside the model folder")
        if not file.is_file():
            raise ModelFolderError(f"{entry.path}: listed in the Manifest but missing")
        if file.stat().st_size != entry.size:
            raise ModelFolderError(
                f"{entry.path}: {file.stat().st_size} bytes, Manifest says {entry.size}"
            )
    check_weights(manifest, str(path))
    return manifest


def check_weights(manifest: Manifest, where: str) -> None:
    """Raise ModelFolderError unless the Model Version has safetensors weights."""
    if not any(f.path.endswith(".safetensors") for f in manifest.files):
        raise ModelFolderError(f"{where}: no .safetensors weights in this Model Version")
