"""The real zero-shot code path, with a tiny local model and no network."""

from pathlib import Path

import pytest

from inference_server.classifier import ZeroShotClassifier


@pytest.fixture(scope="module")
def classifier(tiny_model_dir: Path) -> ZeroShotClassifier:
    return ZeroShotClassifier(tiny_model_dir)


def test_single_label_scores_add_up_to_one(classifier: ZeroShotClassifier) -> None:
    [result] = classifier.classify(["this is about sports"], ["sports", "cooking"], False)

    assert sorted(s.label for s in result) == ["cooking", "sports"]
    assert sum(s.score for s in result) == pytest.approx(1.0, abs=1e-5)
    assert [s.score for s in result] == sorted((s.score for s in result), reverse=True)


def test_multi_label_scores_each_label_alone(classifier: ZeroShotClassifier) -> None:
    results = classifier.classify(["sports", "cooking ."], ["sports", "cooking", "this"], True)

    assert len(results) == 2
    for result in results:
        assert len(result) == 3
        assert all(0.0 <= s.score <= 1.0 for s in result)


def test_refuses_pickle_weights(tiny_model_dir: Path, tmp_path: Path) -> None:
    """Without a safetensors file, loading fails instead of falling back to pickle."""
    folder = tmp_path / "pickle-only"
    folder.mkdir()
    for file in tiny_model_dir.iterdir():
        if file.suffix != ".safetensors":
            (folder / file.name).write_bytes(file.read_bytes())
    (folder / "pytorch_model.bin").write_bytes(b"pickle would run code here")

    with pytest.raises(OSError, match=r"safetensors|model\.safetensors"):
        ZeroShotClassifier(folder)
