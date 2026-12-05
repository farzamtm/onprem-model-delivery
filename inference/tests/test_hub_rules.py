"""The copied Manifest rules must match the Model Hub's (ADR 0003).

The rules are copied, not shared, so this test reads the hub's own source from
../hub and fails if the two copies drift apart: an allowlist or name rule changed on
one side only would otherwise surface as a refused Model Version at a customer.
The hub's names.py needs only pydantic, so it is loaded directly. Its manifest.py
imports names.py as model_hub.names, so it is loaded with that module standing in.

Known older differences, not compared here: the hub's Manifest model allows an empty
file list and checks file types only when publishing, the Inference Server's refuses
both when reading.
"""

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import ValidationError

from inference_server import manifest

HUB_SRC = Path(__file__).resolve().parents[2] / "hub" / "src" / "model_hub"


def _hub_names() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hub_names", HUB_SRC / "names.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _hub_constant(name: str) -> object:
    tree = ast.parse((HUB_SRC / "manifest.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            value = node.value
            if isinstance(value, ast.Call):  # frozenset({...})
                value = value.args[0]
            return ast.literal_eval(value)
    raise AssertionError(f"{name} not found in the hub's manifest.py")


def _hub_manifest_module(names: ModuleType) -> ModuleType:
    """The hub's manifest.py, with its `model_hub.names` import pointing at names."""
    stand_ins = {"model_hub": ModuleType("model_hub"), "model_hub.names": names}
    saved = {key: sys.modules.get(key) for key in stand_ins}
    sys.modules.update(stand_ins)
    try:
        spec = importlib.util.spec_from_file_location("hub_manifest", HUB_SRC / "manifest.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key)
            else:  # pragma: no cover - model_hub isn't installed in this project
                sys.modules[key] = value
    return module


hub_names = _hub_names()
hub_manifest = _hub_manifest_module(hub_names)

NAMES = ["bart-large-mnli", "v1", "v1.2_rc-3", "a" * 100, "a" * 101, ".hidden", "a..b", "",
         "-x", "x/y", "x y", "ü"]  # fmt: skip
PATHS = ["config.json", "tokenizer/vocab.json", "../x.json", "/abs.json", "a//b.json",
         "./a.json", "a/./b.json", ".git/config.json", "a\\b.json", "x.json/", "",
         "dir/.hidden.json", "with space.md"]  # fmt: skip


def test_allowed_file_types_match_the_hub() -> None:
    assert set(_hub_constant("ALLOWED_SUFFIXES")) == set(manifest.ALLOWED_SUFFIXES)  # type: ignore[call-overload]


def test_manifest_filename_matches_the_hub() -> None:
    assert _hub_constant("MANIFEST_FILENAME") == manifest.MANIFEST_FILENAME


def _accepts(check: object, value: str) -> bool:
    try:
        check(value)  # type: ignore[operator]
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("name", NAMES)
def test_name_rule_matches_the_hub(name: str) -> None:
    assert _accepts(manifest.check_name, name) == _accepts(hub_names.validate_model_name, name)


@pytest.mark.parametrize("path", PATHS)
def test_path_rule_matches_the_hub(path: str) -> None:
    def hub_check(value: str) -> None:
        hub_names.validate_file_path(value)
        if Path(value).suffix.lower() not in manifest.ALLOWED_SUFFIXES:
            raise ValueError(value)

    assert _accepts(manifest._check_file_path, path) == _accepts(hub_check, path)


@pytest.mark.parametrize("digest", ["a" * 64, "A" * 64, "a" * 63, "g" * 64])
def test_sha256_rule_matches_the_hub(digest: str) -> None:
    from pydantic import TypeAdapter

    def ours(value: str) -> None:
        try:
            manifest.ManifestFile(path="config.json", size=1, sha256=value)
        except ValidationError as exc:
            raise ValueError(value) from exc

    def hubs(value: str) -> None:
        try:
            TypeAdapter(hub_names.Sha256Hex).validate_python(value)
        except ValidationError as exc:
            raise ValueError(value) from exc

    assert _accepts(ours, digest) == _accepts(hubs, digest)


FILE_LISTS = {
    "normal": ["config.json", "model.safetensors"],
    "same path twice": ["config.json", "config.json", "model.safetensors"],
    "paths differing only in case": ["Vocab.json", "vocab.json", "model.safetensors"],
    "manifest.json": ["manifest.json", "model.safetensors"],
    "Manifest.json": ["Manifest.json", "model.safetensors"],
    "nested manifest.json": ["extra/manifest.json", "model.safetensors"],
}


@pytest.mark.parametrize("paths", FILE_LISTS.values(), ids=FILE_LISTS.keys())
def test_file_list_rule_matches_the_hub(paths: list[str]) -> None:
    data = {
        "model": "demo-model",
        "version": "v1",
        "created_at": "2026-12-01T12:00:00Z",
        "files": [{"path": p, "size": 1, "sha256": "0" * 64} for p in paths],
    }

    def valid(model: type) -> bool:
        try:
            model.model_validate(data)  # type: ignore[attr-defined]
        except ValidationError:
            return False
        return True

    assert valid(manifest.Manifest) == valid(hub_manifest.Manifest)
