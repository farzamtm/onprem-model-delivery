"""The committed API description (hub/docs/openapi.json) must match the code."""

import json
from pathlib import Path

import pytest

from model_hub import cli

COMMITTED = Path(__file__).parents[1] / "docs" / "openapi.json"


def _without_version(spec: dict[str, object]) -> dict[str, object]:
    # The version is bumped by the release workflow; compare everything else.
    info = dict(spec["info"])  # type: ignore[arg-type]
    info.pop("version")
    return {**spec, "info": info}


def test_committed_openapi_matches_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["--storage-dir", str(tmp_path / "s"), "--tokens-file", str(tmp_path / "t.json")]
    assert cli.main([*args, "openapi"]) == 0
    generated = json.loads(capsys.readouterr().out)

    committed = json.loads(COMMITTED.read_text())
    assert _without_version(committed) == _without_version(generated), (
        "hub/docs/openapi.json is out of date. Regenerate it from hub/ with: "
        "uv run model-hub openapi > docs/openapi.json"
    )
