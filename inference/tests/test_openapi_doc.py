"""The committed API description (inference/docs/openapi.json) must match the code."""

import json
from pathlib import Path

import pytest

from inference_server import cli

COMMITTED = Path(__file__).parents[1] / "docs" / "openapi.json"


def _without_version(spec: dict[str, object]) -> dict[str, object]:
    # The version is bumped by the release workflow; compare everything else.
    info = dict(spec["info"])  # type: ignore[arg-type]
    info.pop("version")
    return {**spec, "info": info}


def test_committed_openapi_matches_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["openapi"]) == 0
    generated = json.loads(capsys.readouterr().out)

    committed = json.loads(COMMITTED.read_text())
    assert _without_version(committed) == _without_version(generated), (
        "inference/docs/openapi.json is out of date. Regenerate it from inference/ with: "
        "uv run inference-server openapi > docs/openapi.json"
    )
