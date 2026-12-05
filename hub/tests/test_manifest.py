import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from model_hub.manifest import (
    Manifest,
    UnsafeModelError,
    build_manifest,
    parse_stored_manifest,
    sha256_file,
)
from tests.conftest import WEIGHTS


def test_build_manifest_lists_files_with_checksums(model_dir: Path) -> None:
    manifest = build_manifest(model_dir, "demo-model", "v1")

    assert manifest.model == "demo-model"
    assert manifest.version == "v1"
    assert [f.path for f in manifest.files] == [
        "config.json",
        "model.safetensors",
        "tokenizer/vocab.txt",
    ]
    weights = manifest.get_file("model.safetensors")
    assert weights is not None
    assert weights.size == len(WEIGHTS)
    assert weights.sha256 == hashlib.sha256(WEIGHTS).hexdigest()
    assert manifest.total_size == sum(f.size for f in manifest.files)
    assert manifest.get_file("missing.bin") is None


def test_sha256_file_reads_in_chunks(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(WEIGHTS)
    assert sha256_file(path, chunk_size=7) == hashlib.sha256(WEIGHTS).hexdigest()


@pytest.mark.parametrize(
    "name",
    [
        "pytorch_model.bin",
        "model.pt",
        "weights.CKPT",
        "x.pkl",
        "model.joblib",
        "weights.npy",
        "arrays.npz",
        "LICENSE",
        "tokenizer/extra.py",
    ],
)
def test_build_manifest_rejects_files_outside_allowlist(model_dir: Path, name: str) -> None:
    (model_dir / name).write_bytes(b"pickle")
    with pytest.raises(UnsafeModelError, match="file type not allowed"):
        build_manifest(model_dir, "demo-model", "v1")


@pytest.mark.parametrize(
    "name",
    ["README.md", "spiece.model", "merges.txt", "generation_config.json", "Special_Tokens.JSON"],
)
def test_build_manifest_accepts_allowlisted_files(model_dir: Path, name: str) -> None:
    (model_dir / name).write_bytes(b"ok")
    paths = [f.path for f in build_manifest(model_dir, "demo-model", "v1").files]
    assert name in paths


def test_build_manifest_requires_safetensors(model_dir: Path) -> None:
    (model_dir / "model.safetensors").unlink()
    with pytest.raises(UnsafeModelError, match=r"no \.safetensors"):
        build_manifest(model_dir, "demo-model", "v1")


def test_build_manifest_requires_directory(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        build_manifest(tmp_path / "missing", "demo-model", "v1")


@pytest.mark.parametrize(
    ("field", "value"),
    [("model", "../x"), ("version", "a/b"), ("path", "../x"), ("sha256", "nothex")],
)
def test_manifest_rejects_bad_values(field: str, value: str) -> None:
    data = {
        "model": "demo-model",
        "version": "v1",
        "created_at": datetime.now(UTC).isoformat(),
        "files": [{"path": "config.json", "size": 1, "sha256": "0" * 64}],
    }
    if field in ("path", "sha256"):
        data["files"][0][field] = value
    else:
        data[field] = value
    with pytest.raises(ValidationError):
        Manifest.model_validate(data)


def _manifest_data(files: list[dict[str, object]]) -> dict[str, object]:
    return {
        "model": "demo-model",
        "version": "v1",
        "created_at": datetime.now(UTC).isoformat(),
        "files": files,
    }


def test_manifest_rejects_a_path_listed_twice() -> None:
    entry = {"path": "config.json", "size": 1, "sha256": "0" * 64}
    with pytest.raises(ValidationError, match=r"lists a path more than once: config\.json"):
        Manifest.model_validate(_manifest_data([entry, {**entry, "sha256": "f" * 64}]))


def test_manifest_rejects_manifest_json_as_model_file() -> None:
    entry = {"path": "manifest.json", "size": 1, "sha256": "0" * 64}
    with pytest.raises(ValidationError, match=r"lists manifest\.json as a model file"):
        Manifest.model_validate(_manifest_data([entry]))


def test_build_manifest_skips_an_old_manifest(model_dir: Path) -> None:
    (model_dir / "manifest.json").write_text("{}")
    manifest = build_manifest(model_dir, "demo-model", "v1")
    assert "manifest.json" not in [f.path for f in manifest.files]


@pytest.mark.parametrize("path", ["Manifest.json", "MANIFEST.JSON"])
def test_manifest_rejects_manifest_json_in_any_case(path: str) -> None:
    entry = {"path": path, "size": 1, "sha256": "0" * 64}
    with pytest.raises(ValidationError, match=r"lists manifest\.json as a model file"):
        Manifest.model_validate(_manifest_data([entry]))


def test_manifest_rejects_paths_differing_only_in_case() -> None:
    files = [
        {"path": "Vocab.json", "size": 1, "sha256": "0" * 64},
        {"path": "vocab.json", "size": 1, "sha256": "f" * 64},
    ]
    with pytest.raises(ValidationError, match=r"lists a path more than once: vocab\.json"):
        Manifest.model_validate(_manifest_data(files))


def test_build_manifest_keeps_a_nested_manifest_json(model_dir: Path) -> None:
    (model_dir / "extra").mkdir()
    (model_dir / "extra" / "manifest.json").write_text("{}")
    manifest = build_manifest(model_dir, "demo-model", "v1")
    assert "extra/manifest.json" in [f.path for f in manifest.files]


def test_stored_manifest_listing_manifest_json_is_still_readable() -> None:
    """Published before the manifest.json rule: the entry is dropped, the rest kept."""
    old = _manifest_data(
        [
            {"path": "manifest.json", "size": 9, "sha256": "0" * 64},
            {"path": "model.safetensors", "size": 1, "sha256": "f" * 64},
        ]
    )
    manifest = parse_stored_manifest(json.dumps(old))
    assert [f.path for f in manifest.files] == ["model.safetensors"]
