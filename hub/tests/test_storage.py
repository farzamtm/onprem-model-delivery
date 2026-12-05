from pathlib import Path

import pytest

from model_hub.config import Settings
from model_hub.manifest import build_manifest
from model_hub.names import InvalidNameError, ModelVersion
from model_hub.ranges import ByteRange
from model_hub.storage import (
    LocalStorage,
    NotFoundError,
    VersionExistsError,
    create_storage,
)
from tests.conftest import WEIGHTS

V1 = ModelVersion("demo-model", "v1")


def test_empty_storage(storage: LocalStorage) -> None:
    assert storage.list_models() == []
    assert storage.list_versions("demo-model") == []


def test_publish_and_list(published: LocalStorage) -> None:
    assert published.list_models() == ["demo-model", "other-model"]
    assert published.list_versions("demo-model") == ["v1", "v2"]


def test_publish_copies_files_and_manifest(published: LocalStorage) -> None:
    manifest = published.read_manifest(V1)
    assert [f.path for f in manifest.files] == [
        "config.json",
        "model.safetensors",
        "tokenizer/vocab.txt",
    ]
    version_dir = published.root / "demo-model" / "v1"
    assert (version_dir / "model.safetensors").read_bytes() == WEIGHTS
    assert not (version_dir / ".cache").exists()


def test_publish_never_overwrites(published: LocalStorage, model_dir: Path) -> None:
    with pytest.raises(VersionExistsError):
        published.publish(model_dir, build_manifest(model_dir, "demo-model", "v1"))


def test_failed_publish_leaves_no_trace(storage: LocalStorage, model_dir: Path) -> None:
    manifest = build_manifest(model_dir, "demo-model", "v1")
    (model_dir / "config.json").unlink()  # disappears between manifest and copy

    with pytest.raises(FileNotFoundError):
        storage.publish(model_dir, manifest)

    assert storage.list_versions("demo-model") == []
    assert list((storage.root / "demo-model").iterdir()) == []


def test_unpublished_folders_are_invisible(published: LocalStorage) -> None:
    (published.root / "demo-model" / "v3").mkdir()  # no manifest yet
    (published.root / "demo-model" / ".tmp-v4-abc").mkdir()
    (published.root / ".hidden").mkdir()
    (published.root / "empty-model").mkdir()

    assert published.list_models() == ["demo-model", "other-model"]
    assert published.list_versions("demo-model") == ["v1", "v2"]


def test_read_manifest_missing(published: LocalStorage) -> None:
    with pytest.raises(NotFoundError):
        published.read_manifest(ModelVersion("demo-model", "v9"))


@pytest.mark.parametrize(
    ("start", "end", "chunk_size"),
    [(0, len(WEIGHTS) - 1, 1000), (100, 199, 7), (len(WEIGHTS) - 1, len(WEIGHTS) - 1, 64)],
)
def test_iter_file_ranges(published: LocalStorage, start: int, end: int, chunk_size: int) -> None:
    chunks = list(published.iter_file(V1, "model.safetensors", ByteRange(start, end), chunk_size))
    assert b"".join(chunks) == WEIGHTS[start : end + 1]
    assert all(len(c) <= chunk_size for c in chunks)


def test_iter_file_stops_at_end_of_file(published: LocalStorage) -> None:
    data = b"".join(
        published.iter_file(V1, "model.safetensors", ByteRange(0, len(WEIGHTS) + 50), 4096)
    )
    assert data == WEIGHTS


@pytest.mark.parametrize(
    ("model", "version", "path"),
    [
        ("../x", "v1", "config.json"),
        ("demo-model", "..", "config.json"),
        ("demo-model", "v1", "../v2/x"),
    ],
)
def test_iter_file_rejects_traversal(
    published: LocalStorage, model: str, version: str, path: str
) -> None:
    with pytest.raises(InvalidNameError):
        list(published.iter_file(ModelVersion(model, version), path, ByteRange(0, 10), 10))


def test_create_storage_builds_the_configured_backend(tmp_path: Path) -> None:
    storage = create_storage(Settings(storage_backend="local", storage_dir=tmp_path / "m"))
    assert isinstance(storage, LocalStorage)
    assert storage.root == tmp_path / "m"
