import fcntl
import logging
import threading
import time
from pathlib import Path

import pytest
from pydantic import BaseModel

from model_hub.jsonstore import InvalidFileError, JsonFileStore


class _Items(BaseModel):
    items: list[str] = []


@pytest.fixture
def store(tmp_path: Path) -> JsonFileStore[_Items]:
    return JsonFileStore(tmp_path / "data" / "items.json", _Items, "items file", InvalidFileError)


def _add(store: JsonFileStore[_Items], item: str) -> None:
    with store.changing() as current:
        store.write(_Items(items=[*current.items, item]))


def test_unreadable_file_while_serving_keeps_the_last_good_content(
    store: JsonFileStore[_Items], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _add(store, "a")
    assert store.read(strict=False).items == ["a"]
    _add(store, "b")  # changed on disk, so it is read again …

    def denied(self: Path) -> bytes:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_bytes", denied)  # … but now can't be read
    with caplog.at_level(logging.ERROR, logger="model_hub"):
        assert store.read(strict=False).items == ["a"]
        assert store.read(strict=False).items == ["a"]
    assert caplog.text.count("cannot read") == 1  # logged once until the file changes
    assert "Permission denied; keeping what was read before" in caplog.text
    with pytest.raises(PermissionError):
        store.read(strict=True)


def test_unreadable_folder_while_serving_keeps_the_last_good_content(
    store: JsonFileStore[_Items], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _add(store, "a")
    assert store.read(strict=False).items == ["a"]

    def denied(self: Path, **_kwargs: object) -> object:
        raise PermissionError(13, "Permission denied")  # no filename: the path is shown

    monkeypatch.setattr(Path, "stat", denied)
    with caplog.at_level(logging.ERROR, logger="model_hub"):
        assert store.read(strict=False).items == ["a"]
    assert f"cannot read {store.path}: Permission denied" in caplog.text
    with pytest.raises(PermissionError):
        store.read(strict=True)


def test_a_second_writer_waits_for_the_first(store: JsonFileStore[_Items]) -> None:
    _add(store, "a")
    lock_path = store.path.with_name(".items.json.lock")
    other = JsonFileStore(store.path, _Items, "items file", InvalidFileError)  # e.g. another CLI
    done = threading.Event()

    with lock_path.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # the first writer is still busy
        writer = threading.Thread(target=lambda: (_add(other, "b"), done.set()))
        writer.start()
        time.sleep(0.2)
        assert not done.is_set()  # waiting, not overwriting
    writer.join(5)
    assert done.is_set()
    assert store.read(strict=True).items == ["a", "b"]


def test_concurrent_writers_lose_no_update(store: JsonFileStore[_Items]) -> None:
    writers = [
        threading.Thread(
            target=_add,
            args=(JsonFileStore(store.path, _Items, "items file", InvalidFileError), f"i{n}"),
        )
        for n in range(20)
    ]
    for w in writers:
        w.start()
    for w in writers:
        w.join(10)
    assert sorted(store.read(strict=True).items) == sorted(f"i{n}" for n in range(20))
