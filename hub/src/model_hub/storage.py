"""Where Model Versions are stored.

`Storage` is the seam: the hub only talks to this interface. `LocalStorage`
keeps files in a folder (dev and on-prem demo). The API and CLI get their
storage from `create_storage`, so an Azure Blob implementation is added there
only (see docs/adr/0001).

Layout: <root>/<model>/<version>/manifest.json plus the model files.
A version counts as published only once its manifest exists.
"""

import shutil
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Protocol

from model_hub.config import Settings
from model_hub.manifest import MANIFEST_FILENAME, Manifest, parse_stored_manifest
from model_hub.names import ModelVersion, is_hidden, validate_file_path, validate_model_name
from model_hub.ranges import ByteRange


class VersionExistsError(Exception):
    pass


class NotFoundError(Exception):
    pass


class Storage(Protocol):
    def list_models(self) -> list[str]: ...

    def list_versions(self, model: str) -> list[str]: ...

    def read_manifest(self, model_version: ModelVersion) -> Manifest: ...

    def iter_file(
        self, model_version: ModelVersion, path: str, byte_range: ByteRange, chunk_size: int
    ) -> Iterator[bytes]: ...

    def publish(self, source_dir: Path, manifest: Manifest) -> None: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _version_dir(self, model_version: ModelVersion) -> Path:
        return self.root / model_version.model / model_version.version

    def list_models(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            p.name
            for p in self.root.iterdir()
            if not is_hidden(p.name) and self.list_versions(p.name)
        )

    def list_versions(self, model: str) -> list[str]:
        model_dir = self.root / validate_model_name(model)
        if not model_dir.is_dir():
            return []
        return sorted(
            p.name
            for p in model_dir.iterdir()
            if not is_hidden(p.name) and (p / MANIFEST_FILENAME).is_file()
        )

    def read_manifest(self, model_version: ModelVersion) -> Manifest:
        manifest_path = self._version_dir(model_version) / MANIFEST_FILENAME
        if not manifest_path.is_file():
            raise NotFoundError(f"{model_version} not found")
        return parse_stored_manifest(manifest_path.read_text())

    def iter_file(
        self, model_version: ModelVersion, path: str, byte_range: ByteRange, chunk_size: int
    ) -> Iterator[bytes]:
        """Yield the bytes of byte_range from a file in a Model Version."""
        file_path = self._version_dir(model_version) / validate_file_path(path)
        with file_path.open("rb") as fh:
            fh.seek(byte_range.start)
            remaining = byte_range.length
            while remaining > 0:
                chunk = fh.read(min(chunk_size, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    def publish(self, source_dir: Path, manifest: Manifest) -> None:
        """Copy a Model Version into storage. Published versions are never overwritten.

        Files are copied to a hidden temp folder first, the manifest is written
        last, and the folder is renamed in one step, so a half-copied version is
        never visible.
        """
        target = self._version_dir(manifest.model_version)
        if target.exists():
            raise VersionExistsError(f"{manifest.model_version} already exists")

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".tmp-{manifest.version}-{uuid.uuid4().hex}"
        try:
            for entry in manifest.files:
                dest = tmp / entry.path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_dir / entry.path, dest)
            (tmp / MANIFEST_FILENAME).write_text(manifest.model_dump_json(indent=2))
            tmp.rename(target)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


_BACKENDS: dict[str, Callable[[Settings], Storage]] = {
    "local": lambda settings: LocalStorage(settings.storage_dir),
}


def create_storage(settings: Settings) -> Storage:
    """Build the storage chosen by MODEL_HUB_STORAGE_BACKEND."""
    return _BACKENDS[settings.storage_backend](settings)
