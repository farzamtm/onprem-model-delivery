import logging
import threading
from pathlib import Path

import pytest

from inference_server import model
from inference_server.manifest import ModelFolderError
from inference_server.model import (
    LOAD_FAILED_EXIT_CODE,
    ActiveModel,
    ModelBusyError,
    ModelNotReadyError,
    ModelSlot,
    Status,
    WrongTaskError,
)
from tests.conftest import FakeClassifier, FakeGenerator, wait_loaded


def test_broken_folder_fails_before_loading(tmp_path: Path) -> None:
    with pytest.raises(ModelFolderError):
        ModelSlot(tmp_path, FakeClassifier)


def test_loads_in_background(fake_model_dir: Path, blocked_loader) -> None:
    loader, release = blocked_loader
    slot = ModelSlot(fake_model_dir, loader)
    slot.start_loading()

    assert slot.status is Status.LOADING
    assert slot.engine is None

    release.set()
    assert wait_loaded(slot) is Status.READY
    assert isinstance(slot.engine, FakeClassifier)


def test_failed_load_is_logged_and_stops_the_server(
    fake_model_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_model_dir: Path) -> FakeClassifier:
        raise OSError("weights unreadable")

    stopped = threading.Event()
    slot = ModelSlot(fake_model_dir, broken, on_failure=stopped.set)
    slot.start_loading()

    assert stopped.wait(5)
    assert slot.status is Status.FAILED
    assert slot.engine is None
    assert "failed to load model=demo-model/v1, stopping the server" in caplog.text
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)


def test_exit_process_exits_with_its_own_code(monkeypatch: pytest.MonkeyPatch) -> None:
    codes: list[int] = []
    monkeypatch.setattr(model.os, "_exit", codes.append)
    monkeypatch.setattr(model.logging, "shutdown", lambda: None)

    model.exit_process()

    assert codes == [LOAD_FAILED_EXIT_CODE]


def test_use_before_the_model_is_loaded_names_the_status(
    fake_model_dir: Path, blocked_loader: tuple[object, object]
) -> None:
    loader, _release = blocked_loader
    slot = ModelSlot(fake_model_dir, loader)  # type: ignore[arg-type]
    with pytest.raises(ModelNotReadyError) as not_ready, slot.classifier(timeout=1):
        pass  # pragma: no cover
    assert not_ready.value.status is Status.LOADING


def test_use_lets_one_request_in_at_a_time(fake_model_dir: Path) -> None:
    slot = ModelSlot(fake_model_dir, FakeClassifier)
    slot.start_loading()
    assert wait_loaded(slot) is Status.READY
    with slot.classifier(timeout=1) as engine:
        assert isinstance(engine, FakeClassifier)
        with pytest.raises(ModelBusyError) as busy, slot.classifier(timeout=0.01):
            pass  # pragma: no cover
    assert busy.value.timeout == 0.01
    with slot.classifier(timeout=0.01):  # released again
        pass


def test_active_model_switches_only_to_a_loaded_slot(fake_model_dir: Path) -> None:
    first = ModelSlot(fake_model_dir, FakeClassifier)
    first.load()
    active = ActiveModel(first)
    unloaded = ModelSlot(fake_model_dir, FakeClassifier)

    with pytest.raises(ValueError, match="is loading, not ready"):
        active.switch(unloaded)
    assert active.slot is first

    unloaded.load()
    active.switch(unloaded)
    assert active.slot is unloaded


def test_engine_for_another_task_is_refused(fake_model_dir: Path) -> None:
    slot = ModelSlot(fake_model_dir, FakeClassifier)
    assert slot.task is None
    slot.load()
    assert slot.task == "classify"

    with pytest.raises(WrongTaskError) as wrong, slot.generator(timeout=1):
        pass  # pragma: no cover

    assert (wrong.value.asked, wrong.value.loaded) == ("generate", "classify")
    assert (
        str(wrong.value)
        == "model demo-model/v1 answers /v1/model/classifier, not /v1/model/generative"
    )


def test_generator_slot_hands_out_its_generator(fake_model_dir: Path) -> None:
    slot = ModelSlot(fake_model_dir, FakeGenerator)
    slot.load()
    with slot.generator(timeout=1) as generator:
        assert generator is slot.engine
    with pytest.raises(WrongTaskError), slot.classifier(timeout=1):
        pass  # pragma: no cover
