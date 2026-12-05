"""The Manifest: the list of files in a Model Version with sizes and sha256 checksums."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from model_hub.names import (
    ModelVersion,
    Sha256Hex,
    is_hidden,
    validate_file_path,
    validate_model_name,
    validate_version,
)

MANIFEST_FILENAME = "manifest.json"

# Only file types that can't run code when loaded. Weights must be safetensors;
# pickle-based formats (.bin, .pt, .pkl, .joblib, .npy, ...) and unknown types are refused.
# .json/.txt cover configs and tokenizers, .model is a SentencePiece (protobuf) tokenizer.
# The Inference Server copies these rules (inference/src/inference_server/manifest.py,
# ADR 0003); change both together.
ALLOWED_SUFFIXES = frozenset({".safetensors", ".json", ".txt", ".model", ".md"})


class UnsafeModelError(ValueError):
    pass


def is_manifest_path(path: str) -> bool:
    """True for manifest.json in any letter case, the name clients write the Manifest to.

    Case is ignored because macOS and Windows file systems ignore it: a model file
    `Manifest.json` would land on the Manifest there.
    """
    return path.lower() == MANIFEST_FILENAME


class ManifestFile(BaseModel):
    path: str
    size: int = Field(ge=0)
    sha256: Sha256Hex

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        return validate_file_path(value)


class Manifest(BaseModel):
    model: str
    version: str
    created_at: datetime
    files: list[ManifestFile]

    @field_validator("model")
    @classmethod
    def _check_model(cls, value: str) -> str:
        return validate_model_name(value)

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        return validate_version(value)

    @field_validator("files")
    @classmethod
    def _each_path_once(cls, files: list[ManifestFile]) -> list[ManifestFile]:
        """Every path once, ignoring letter case, and never manifest.json itself.

        Clients write the Manifest to manifest.json, and on macOS and Windows `A.json`
        and `a.json` are the same file. The Inference Server applies the same rule to
        Manifests it downloads; its drift test (inference/tests/test_hub_rules.py)
        compares the two.
        """
        if any(is_manifest_path(f.path) for f in files):
            raise ValueError(f"lists {MANIFEST_FILENAME} as a model file")
        counts = Counter(f.path.lower() for f in files)
        duplicates = sorted(path for path, count in counts.items() if count > 1)
        if duplicates:
            raise ValueError(f"lists a path more than once: {', '.join(duplicates)}")
        return files

    @property
    def model_version(self) -> ModelVersion:
        return ModelVersion(self.model, self.version)

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)

    def get_file(self, path: str) -> ManifestFile | None:
        return next((f for f in self.files if f.path == path), None)


def parse_stored_manifest(text: str) -> Manifest:
    """A Manifest as stored by publish, readable even if it predates the rules above.

    Before the manifest.json rule, publishing from a folder that held an old Manifest
    listed that file as a model file. Its listed checksum is the old file's, which the
    stored Manifest has since replaced, so the entry could never be downloaded
    correctly. Dropping it keeps such Model Versions working without changing them
    (Model Versions never change once published).
    """
    data = json.loads(text)
    data["files"] = [f for f in data.get("files", []) if not is_manifest_path(f.get("path", ""))]
    return Manifest.model_validate(data)


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(source_dir: Path, model: str, version: str) -> Manifest:
    """Build a Manifest for every non-hidden file under source_dir.

    A manifest.json at the top of source_dir (e.g. when publishing from a downloaded
    Model Version folder) is skipped: it is the old Manifest, not a model file.

    Raises UnsafeModelError if the folder holds a file type outside ALLOWED_SUFFIXES
    or no .safetensors file at all.
    """
    if not source_dir.is_dir():
        raise FileNotFoundError(f"not a directory: {source_dir}")

    files: list[ManifestFile] = []
    for path in sorted(source_dir.rglob("*")):
        rel = path.relative_to(source_dir)
        if any(is_hidden(part) for part in rel.parts) or not path.is_file():
            continue
        if is_manifest_path(rel.as_posix()):
            continue
        if path.suffix.lower() not in ALLOWED_SUFFIXES:
            raise UnsafeModelError(
                f"{rel.as_posix()}: file type not allowed "
                f"(allowed: {', '.join(sorted(ALLOWED_SUFFIXES))}); weights must be safetensors"
            )
        files.append(
            ManifestFile(path=rel.as_posix(), size=path.stat().st_size, sha256=sha256_file(path))
        )

    if not any(f.path.endswith(".safetensors") for f in files):
        raise UnsafeModelError(f"{source_dir}: no .safetensors file found")

    return Manifest(model=model, version=version, created_at=datetime.now(UTC), files=files)
