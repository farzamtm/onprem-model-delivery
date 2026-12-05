import json
from pathlib import Path

import pytest

from inference_server.manifest import ModelFolderError, load_manifest


def _edit(folder: Path, **changes: object) -> None:
    path = folder / "manifest.json"
    data = json.loads(path.read_text())
    data.update(changes)
    path.write_text(json.dumps(data))


def test_valid_folder(fake_model_dir: Path) -> None:
    manifest = load_manifest(fake_model_dir)
    assert (manifest.model, manifest.version) == ("demo-model", "v1")
    assert [f.path for f in manifest.files] == ["config.json", "model.safetensors"]


def test_missing_manifest(tmp_path: Path) -> None:
    with pytest.raises(ModelFolderError, match="not a Model Version folder"):
        load_manifest(tmp_path)


def test_invalid_manifest(fake_model_dir: Path) -> None:
    (fake_model_dir / "manifest.json").write_text("{not json")
    with pytest.raises(ModelFolderError, match="not a valid Manifest"):
        load_manifest(fake_model_dir)


def test_missing_file(fake_model_dir: Path) -> None:
    (fake_model_dir / "config.json").unlink()
    with pytest.raises(ModelFolderError, match=r"config\.json: listed in the Manifest but missing"):
        load_manifest(fake_model_dir)


def test_wrong_size(fake_model_dir: Path) -> None:
    (fake_model_dir / "model.safetensors").write_bytes(b"\0" * 10)  # e.g. a cut-off download
    with pytest.raises(ModelFolderError, match="10 bytes, Manifest says 64"):
        load_manifest(fake_model_dir)


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "/etc/passwd.txt",
        "a/../b.json",
        ".hidden.json",
        "a\\b.json",
        "./a.json",
        "",
    ],
)
def test_unsafe_paths_are_refused(fake_model_dir: Path, path: str) -> None:
    _edit(fake_model_dir, files=[{"path": path, "size": 1, "sha256": "0" * 64}])
    with pytest.raises(ModelFolderError, match="invalid file path"):
        load_manifest(fake_model_dir)


@pytest.mark.parametrize("path", ["pytorch_model.bin", "model.pt", "model.pkl", "x.joblib", "x.py"])
def test_file_types_that_can_run_code_are_refused(fake_model_dir: Path, path: str) -> None:
    _edit(fake_model_dir, files=[{"path": path, "size": 1, "sha256": "0" * 64}])
    with pytest.raises(ModelFolderError, match="file type not allowed"):
        load_manifest(fake_model_dir)


@pytest.mark.parametrize(
    ("field", "value"), [("model", "../x"), ("version", "v..1"), ("model", "")]
)
def test_invalid_names_are_refused(fake_model_dir: Path, field: str, value: str) -> None:
    _edit(fake_model_dir, **{field: value})
    with pytest.raises(ModelFolderError, match="invalid name"):
        load_manifest(fake_model_dir)


def test_symlink_outside_folder_is_refused(fake_model_dir: Path) -> None:
    secret = fake_model_dir.parent / "secret.json"
    secret.write_text("{}")
    (fake_model_dir / "config.json").unlink()
    (fake_model_dir / "config.json").symlink_to(secret)
    with pytest.raises(ModelFolderError, match="outside the model folder"):
        load_manifest(fake_model_dir)


def test_no_safetensors(fake_model_dir: Path) -> None:
    data = json.loads((fake_model_dir / "manifest.json").read_text())
    _edit(fake_model_dir, files=[f for f in data["files"] if f["path"] == "config.json"])
    with pytest.raises(ModelFolderError, match=r"no \.safetensors"):
        load_manifest(fake_model_dir)


def test_unreadable_manifest_is_reported(
    fake_model_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(self: Path) -> bytes:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_bytes", denied)
    with pytest.raises(ModelFolderError, match=r"cannot read .*manifest\.json: Permission denied"):
        load_manifest(fake_model_dir)
