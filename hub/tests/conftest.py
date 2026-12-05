from pathlib import Path

import pytest

from model_hub.manifest import build_manifest
from model_hub.storage import LocalStorage

WEIGHTS = bytes(range(256)) * 40  # 10 240 bytes, not a real model


@pytest.fixture(autouse=True)
def _assignments_file_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the default ./data/assignments.json of a developer's checkout out of the tests."""
    monkeypatch.chdir(tmp_path)  # and a developer's own .env
    monkeypatch.setenv("MODEL_HUB_ASSIGNMENTS_FILE", str(tmp_path / "assignments.json"))


@pytest.fixture
def model_dir(tmp_path: Path) -> Path:
    """A tiny fake Hugging Face model folder."""
    src = tmp_path / "src-model"
    (src / "tokenizer").mkdir(parents=True)
    (src / "config.json").write_text('{"id2label": {"0": "a", "1": "b"}}')
    (src / "model.safetensors").write_bytes(WEIGHTS)
    (src / "tokenizer" / "vocab.txt").write_text("hello\nworld\n")
    (src / ".cache").mkdir()
    (src / ".cache" / "ignored.lock").write_text("x")
    (src / ".gitattributes").write_text("x")
    return src


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path / "store")


@pytest.fixture
def published(storage: LocalStorage, model_dir: Path) -> LocalStorage:
    """Storage with demo-model v1 and v2 and other-model v1 published."""
    for model, version in [("demo-model", "v1"), ("demo-model", "v2"), ("other-model", "v1")]:
        storage.publish(model_dir, build_manifest(model_dir, model, version))
    return storage
