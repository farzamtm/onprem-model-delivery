"""inference-server evaluate: measure a classifier Model Version before it's assigned."""

import json
import re
import shutil
from pathlib import Path

import pytest

from inference_server import cli, evaluation
from inference_server.classifier import LabelScore
from inference_server.evaluation import (
    DatasetError,
    Example,
    LoadedVersion,
    ModelLoadError,
    evaluate,
    failures,
    load_classifier,
    load_dataset,
    report,
)
from inference_server.manifest import ModelFolderError
from tests.conftest import write_manifest

SAMPLE = Path(__file__).parent.parent / "eval" / "classifier-sample.jsonl"


class KeywordClassifier:
    """Puts first the label that appears in the text, else the first label.

    conftest's FakeClassifier always ranks the first label first, so it can't produce
    both hits and misses; measuring needs both.
    """

    task = "classify"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def classify(
        self, texts: list[str], labels: list[str], multi_label: bool
    ) -> list[list[LabelScore]]:
        assert multi_label is False
        self.calls.append(texts)
        rankings = []
        for text in texts:
            best = next((label for label in labels if label in text), labels[0])
            rest = [label for label in labels if label != best]
            rankings.append([LabelScore(best, 0.9)] + [LabelScore(r, 0.1) for r in rest])
        return rankings


def write_dataset(path: Path, rows: list[object]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def examples(*pairs: tuple[str, str]) -> list[Example]:
    return [Example(i + 1, text, label) for i, (text, label) in enumerate(pairs)]


# --- dataset ---------------------------------------------------------------------------


def test_the_sample_dataset_is_valid_and_balanced() -> None:
    loaded = load_dataset(SAMPLE)
    counts = {
        label: sum(1 for e in loaded if e.label == label) for label in {e.label for e in loaded}
    }
    assert counts == {"complaint": 8, "finance": 8, "praise": 8, "sports": 8, "technology": 8}


def test_dataset_skips_blank_lines_and_keeps_line_numbers(tmp_path: Path) -> None:
    path = tmp_path / "eval.jsonl"
    path.write_text('{"text": "a", "label": " x "}\n\n{"text": "b", "label": "y"}\n')
    assert load_dataset(path) == [Example(1, "a", "x"), Example(3, "b", "y")]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json\n", "eval.jsonl:1: not valid JSON"),
        ('["text", "label"]\n', "eval.jsonl:1: expected"),
        ('{"text": "a"}\n', "eval.jsonl:1: expected"),
        ('{"text": " ", "label": "x"}\n', "eval.jsonl:1: expected"),
        ('{"text": "a", "label": 3}\n', "eval.jsonl:1: expected"),
        ('{"text": "a", "label": "x"}\n{"text": "b", "label": "x"}\n', "two different labels"),
        ("", re.escape("two different labels, found []")),
    ],
)
def test_dataset_errors_name_the_file_and_line(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "eval.jsonl"
    path.write_text(content)
    with pytest.raises(DatasetError, match=message):
        load_dataset(path)


def test_dataset_that_cannot_be_read(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="cannot read"):
        load_dataset(tmp_path / "missing.jsonl")
    binary = tmp_path / "binary.jsonl"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(DatasetError, match="cannot read"):
        load_dataset(binary)


# --- measuring -------------------------------------------------------------------------


def test_evaluate_counts_hits_per_label_and_records_misses() -> None:
    data = examples(
        ("finance news", "finance"),
        ("sports news", "sports"),
        ("plain text", "sports"),  # no keyword: gets "finance", the first label
    )
    result = evaluate(LoadedVersion("demo v1", KeywordClassifier()), data)
    assert (result.correct, result.total) == (2, 3)
    assert result.accuracy == pytest.approx(2 / 3)
    assert [(r.label, r.correct, r.total) for r in result.per_label] == [
        ("finance", 1, 1),
        ("sports", 1, 2),
    ]
    assert [(m.line, m.expected, m.predicted) for m in result.misses] == [(3, "sports", "finance")]


def test_evaluate_sends_texts_in_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evaluation, "BATCH_SIZE", 2)
    classifier = KeywordClassifier()
    data = examples(("a", "x"), ("b", "y"), ("c", "x"))
    evaluate(LoadedVersion("demo v1", classifier), data)
    assert classifier.calls == [["a", "b"], ["c"]]


def test_failures_compare_with_baseline_and_minimum() -> None:
    data = examples(("x", "x"), ("y", "y"), ("z", "y"))
    good = evaluate(LoadedVersion("demo v2", KeywordClassifier()), data[:2])  # 2/2
    weak = evaluate(LoadedVersion("demo v3", KeywordClassifier()), data)  # x, y right; z wrong: 2/3
    assert failures(good, None, None) == []
    assert failures(weak, good, None) == []  # as many correct as the baseline: not worse
    worse = evaluate(
        LoadedVersion("demo v4", KeywordClassifier()), examples(("x", "y"), ("y", "x"))
    )  # 0/2
    assert failures(worse, good, None) == ["0/2 correct, fewer than the baseline demo v2 with 2/2"]
    assert failures(weak, None, 0.9) == ["accuracy 0.67 is below the minimum 0.90"]
    assert failures(weak, None, 0.5) == []


def test_report_shows_scores_and_misses_by_line_only() -> None:
    data = examples(("finance news", "finance"), ("secret customer text", "sports"))
    text = report(evaluate(LoadedVersion("demo v1", KeywordClassifier()), data))
    assert text.splitlines() == [
        "demo v1: accuracy 0.50 (1/2)",
        "  finance  1.00  (1/1)",
        "  sports   0.00  (0/1)",
        "  line 2: expected sports, got finance",
    ]
    assert "secret" not in text


# --- loading Model Versions ------------------------------------------------------------


def test_load_classifier_loads_the_real_model(tiny_model_dir: Path) -> None:
    version = load_classifier(tiny_model_dir)
    assert version.name == "tiny-nli v1"
    result = evaluate(version, load_dataset(SAMPLE))
    assert result.total == 40  # random weights: the score itself means nothing


def test_load_classifier_refuses_a_language_model_before_loading_it(tmp_path: Path) -> None:
    folder = tmp_path / "qwen" / "v1"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"architectures": ["Qwen2ForCausalLM"]}))
    (folder / "model.safetensors").write_bytes(b"not loadable")  # proves nothing is loaded
    write_manifest(folder, model="qwen")
    with pytest.raises(ValueError, match="qwen v1 is a language model; evaluate measures"):
        load_classifier(folder)


def test_load_classifier_reports_weights_that_cannot_be_loaded(
    tiny_model_dir: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "corrupt" / "v1"
    shutil.copytree(tiny_model_dir, folder)
    weights = folder / "model.safetensors"
    weights.write_bytes(weights.read_bytes()[:200])  # cut off: a broken file, Manifest updated
    write_manifest(folder, model="tiny-nli")
    with pytest.raises(ModelLoadError, match="cannot load tiny-nli v1"):
        load_classifier(folder)


def test_load_classifier_refuses_a_broken_folder(tmp_path: Path) -> None:
    with pytest.raises(ModelFolderError):
        load_classifier(tmp_path)


# --- the command -----------------------------------------------------------------------


@pytest.fixture
def fake_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """load_classifier without real models: the folder name decides how good it is."""

    def load(model_dir: Path) -> LoadedVersion:
        if model_dir.name == "broken":
            raise ModelFolderError(f"{model_dir}: manifest.json is missing")
        if model_dir.name == "corrupt":
            raise ModelLoadError(f"{model_dir}: cannot load demo corrupt: bad header")
        classifier = BadClassifier() if model_dir.name == "bad" else KeywordClassifier()
        return LoadedVersion(f"demo {model_dir.name}", classifier)

    monkeypatch.setattr(cli, "load_classifier", load)


class BadClassifier(KeywordClassifier):
    """Always picks the last label."""

    def classify(
        self, texts: list[str], labels: list[str], multi_label: bool
    ) -> list[list[LabelScore]]:
        return [[LabelScore(labels[-1], 0.9)] for _ in texts]


def dataset(tmp_path: Path) -> Path:
    return write_dataset(
        tmp_path / "eval.jsonl",
        [
            {"text": "finance report", "label": "finance"},
            {"text": "sports result", "label": "sports"},
            {"text": "customer message", "label": "finance"},
        ],
    )


def run(tmp_path: Path, *extra: str) -> list[str]:
    return ["evaluate", "--dataset", str(dataset(tmp_path)), *extra]


def test_command_passes(
    tmp_path: Path, fake_load: object, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run(tmp_path, "--model-dir", str(tmp_path / "v2"))) == 0
    out = capsys.readouterr().out
    assert "3 examples, labels finance, sports" in out
    assert "demo v2: accuracy 1.00 (3/3)" in out
    assert "PASSED: demo v2 can be assigned" in out
    assert "customer message" not in out


def test_command_fails_when_worse_than_the_baseline(
    tmp_path: Path, fake_load: object, capsys: pytest.CaptureFixture[str]
) -> None:
    args = run(
        tmp_path, "--model-dir", str(tmp_path / "bad"), "--baseline-dir", str(tmp_path / "v1")
    )
    assert cli.main(args) == evaluation.EXIT_FAILED == 6
    out = capsys.readouterr().out
    assert "baseline demo v1: accuracy 1.00 (3/3)" in out
    assert "FAILED, don't assign demo bad:" in out
    assert "1/3 correct, fewer than the baseline demo v1 with 3/3" in out


def test_command_fails_below_the_minimum(
    tmp_path: Path, fake_load: object, capsys: pytest.CaptureFixture[str]
) -> None:
    args = run(tmp_path, "--model-dir", str(tmp_path / "bad"), "--min-accuracy", "0.5")
    assert cli.main(args) == 6
    assert "accuracy 0.33 is below the minimum 0.50" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["1.5", "-0.1", "most"])
def test_command_rejects_a_bad_minimum(
    tmp_path: Path, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(run(tmp_path, "--model-dir", str(tmp_path / "v2"), "--min-accuracy", value))
    assert exit_info.value.code == 2
    assert "expected a number between 0 and 1" in capsys.readouterr().err


def test_command_reports_a_broken_model_or_dataset(
    tmp_path: Path, fake_load: object, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(run(tmp_path, "--model-dir", str(tmp_path / "broken"))) == 1
    assert "manifest.json is missing" in capsys.readouterr().err
    assert cli.main(run(tmp_path, "--model-dir", str(tmp_path / "corrupt"))) == 1
    assert "error: " in capsys.readouterr().err
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    args = ["evaluate", "--dataset", str(empty), "--model-dir", str(tmp_path / "v2")]
    assert cli.main(args) == 1
    assert "two different labels" in capsys.readouterr().err


def test_command_needs_no_settings_and_loads_real_models(
    tiny_model_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = tmp_path / "baseline"
    shutil.copytree(tiny_model_dir, baseline)
    write_manifest(baseline, model="tiny-nli", version="v0")
    args = run(tmp_path, "--model-dir", str(tiny_model_dir), "--baseline-dir", str(baseline))
    assert cli.main(args) == 0  # same weights, same score: not worse, so it passes
    out = capsys.readouterr().out
    assert "tiny-nli v1: accuracy" in out
    assert "baseline tiny-nli v0: accuracy" in out
