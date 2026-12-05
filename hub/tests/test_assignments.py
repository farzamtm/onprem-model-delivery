import json
import logging
import os
import stat
from pathlib import Path

import pytest

from model_hub.assignments import (
    AssignmentNotFoundError,
    AssignmentStore,
    InvalidAssignmentsFileError,
    dump_assignments,
)
from model_hub.names import InvalidNameError, ModelVersion


@pytest.fixture
def store(tmp_path: Path) -> AssignmentStore:
    return AssignmentStore(tmp_path / "secrets" / "assignments.json")


def _touch(path: Path) -> None:
    """Make sure the mtime differs even on filesystems with coarse timestamps."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def test_missing_file_means_no_assignments(store: AssignmentStore) -> None:
    assert store.records() == []
    assert store.get("acme", "demo-model") is None
    assert store.records() == []
    assert store.get("acme", "demo-model") is None


def test_assign_and_get(store: AssignmentStore) -> None:
    new, previous = store.assign("acme", ModelVersion("demo-model", "v1"))

    assert previous is None
    assert (new.customer, new.model, new.version) == ("acme", "demo-model", "v1")
    assert new.assigned_at.tzinfo is not None
    assert store.get("acme", "demo-model") == new
    assert store.records() == [new]


def test_assign_replaces_previous(store: AssignmentStore) -> None:
    first, _ = store.assign("acme", ModelVersion("demo-model", "v1"))
    other, _ = store.assign("acme", ModelVersion("other-model", "v1"))

    second, previous = store.assign("acme", ModelVersion("demo-model", "v2"))

    assert previous == first
    assert store.get("acme", "demo-model") == second
    assert sorted((r.model, r.version) for r in store.records()) == [
        ("demo-model", "v2"),
        ("other-model", "v1"),
    ]
    assert other in store.records()


def test_customers_are_independent(store: AssignmentStore) -> None:
    store.assign("acme", ModelVersion("demo-model", "v1"))
    store.assign("globex", ModelVersion("demo-model", "v2"))

    assert store.get("acme", "demo-model").version == "v1"  # type: ignore[union-attr]
    assert store.get("globex", "demo-model").version == "v2"  # type: ignore[union-attr]
    assert store.get("initech", "demo-model") is None


def test_unassign(store: AssignmentStore) -> None:
    assigned, _ = store.assign("acme", ModelVersion("demo-model", "v1"))
    kept, _ = store.assign("globex", ModelVersion("demo-model", "v1"))

    assert store.unassign("acme", "demo-model") == assigned
    assert store.get("acme", "demo-model") is None
    assert store.records() == [kept]


def test_unassign_missing(store: AssignmentStore) -> None:
    store.assign("acme", ModelVersion("demo-model", "v1"))
    with pytest.raises(AssignmentNotFoundError, match="no Model Version of other-model"):
        store.unassign("acme", "other-model")


def test_file_is_private(store: AssignmentStore) -> None:
    store.assign("acme", ModelVersion("demo-model", "v1"))
    store.assign("acme", ModelVersion("demo-model", "v2"))
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert sorted(p.name for p in store.path.parent.iterdir()) == [  # no temp files left
        ".assignments.json.lock",
        "assignments.json",
    ]


@pytest.mark.parametrize(
    ("customer", "model", "version", "message"),
    [
        ("../acme", "demo-model", "v1", "invalid customer"),
        ("acme", "../x", "v1", "invalid model name"),
        ("acme", "demo-model", ".v1", "invalid version"),
    ],
)
def test_assign_validates_names(
    store: AssignmentStore, customer: str, model: str, version: str, message: str
) -> None:
    with pytest.raises(InvalidNameError, match=message):
        store.assign(customer, ModelVersion(model, version))
    assert not store.path.exists()


def test_changes_by_another_process_are_picked_up(store: AssignmentStore) -> None:
    """The running hub sees assignments made by the CLI without a restart."""
    hub_view = AssignmentStore(store.path)
    assert hub_view.get("acme", "demo-model") is None

    store.assign("acme", ModelVersion("demo-model", "v1"))
    assert hub_view.get("acme", "demo-model").version == "v1"  # type: ignore[union-attr]

    store.assign("acme", ModelVersion("demo-model", "v2"))
    _touch(store.path)
    assert hub_view.get("acme", "demo-model").version == "v2"  # type: ignore[union-attr]

    store.path.unlink()
    assert hub_view.get("acme", "demo-model") is None


def test_unchanged_file_is_not_reread(
    store: AssignmentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.assign("acme", ModelVersion("demo-model", "v1"))
    store.records()

    def fail(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("file was re-read although unchanged")

    monkeypatch.setattr(Path, "read_text", fail)
    assert len(store.records()) == 1


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"assignments": [{"customer": "../acme", "model": "m", "version": "v1",'
        ' "assigned_at": "2026-01-01T00:00:00Z"}]}',
        json.dumps(
            {
                "assignments": [
                    {"customer": "acme", "model": "m", "version": v, "assigned_at": "2026-01-01"}
                    for v in ("v1", "v2")
                ]
            }
        ),
    ],
)
def test_broken_file_is_an_error_when_strict(store: AssignmentStore, content: str) -> None:
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content)

    with pytest.raises(InvalidAssignmentsFileError, match=r"assignments file .* is invalid"):
        store.records()
    with pytest.raises(InvalidAssignmentsFileError):
        store.assign("acme", ModelVersion("m", "v3"))
    with pytest.raises(InvalidAssignmentsFileError):
        store.records()
    assert store.path.read_text() == content  # never overwritten


def test_duplicate_assignment_is_named(store: AssignmentStore) -> None:
    store.path.parent.mkdir(parents=True)
    entry = {"customer": "acme", "model": "m", "version": "v1", "assigned_at": "2026-01-01"}
    store.path.write_text(json.dumps({"assignments": [entry, entry]}))
    with pytest.raises(InvalidAssignmentsFileError, match="acme/m is assigned more than once"):
        store.records()


def test_broken_file_keeps_last_good_records_when_lenient(
    store: AssignmentStore, caplog: pytest.LogCaptureFixture
) -> None:
    hub_view = AssignmentStore(store.path)
    store.assign("acme", ModelVersion("demo-model", "v1"))
    assert hub_view.get("acme", "demo-model") is not None

    store.path.write_text("{ broken json")
    with caplog.at_level(logging.ERROR, logger="model_hub"):
        first = hub_view.get("acme", "demo-model")
        second = hub_view.get("acme", "demo-model")

    assert first == second
    assert first is not None
    assert first.version == "v1"
    assert caplog.text.count("is invalid") == 1  # logged once, not per request
    assert "keeping what was read before" in caplog.text

    store.path.write_text("{ still broken }")
    _touch(store.path)
    with caplog.at_level(logging.ERROR, logger="model_hub"):
        hub_view.get("acme", "demo-model")
    assert caplog.text.count("is invalid") == 2  # a new broken version is logged again


def test_dump_assignments(store: AssignmentStore) -> None:
    store.assign("acme", ModelVersion("demo-model", "v1"))
    shown = json.loads(dump_assignments(store.records()))
    assert shown[0]["customer"] == "acme"
    assert shown[0]["version"] == "v1"
    assert shown[0]["assigned_at"].startswith("20")
