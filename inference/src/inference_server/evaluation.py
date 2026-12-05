"""Measure a classifier Model Version on a labelled dataset before it's assigned.

    inference-server evaluate --dataset eval/classifier-sample.jsonl \\
        --model-dir /models/bart-large-mnli/v2 --baseline-dir /models/bart-large-mnli/v1

The dataset is a JSONL file, one example per line: {"text": "...", "label": "..."}. Every
label that appears in the file is a candidate label for every text, the same way a caller
of /v1/model/classifier names its labels. A text counts as correct when its best-scoring
label is the expected one.

The check fails (exit code 6) when the new Model Version scores below the baseline or
below --min-accuracy. Run it on our side before `model-hub assign`; the Model Hub itself
doesn't run models. Only classifiers are measured: a language model has no single right
answer per text. The report names wrong examples by line number, never by their text.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from inference_server.classifier import Classifier, ZeroShotClassifier
from inference_server.engines import model_task
from inference_server.manifest import load_manifest

EXIT_FAILED = 6  # 3 (load failed), 4 and 5 (download) mean other things to Docker
BATCH_SIZE = 8


class DatasetError(ValueError):
    """The dataset file can't be used; the message names the file and line."""


class ModelLoadError(RuntimeError):
    """The Model Version's folder is valid, but its model can't be loaded."""


@dataclass(frozen=True)
class Example:
    line: int
    text: str
    label: str


@dataclass(frozen=True)
class LoadedVersion:
    """A Model Version loaded for measuring: its name from the Manifest, and its classifier."""

    name: str  # "<model> <version>"
    classifier: Classifier


@dataclass(frozen=True)
class Miss:
    line: int
    expected: str
    predicted: str


@dataclass(frozen=True)
class LabelResult:
    label: str
    correct: int
    total: int


@dataclass(frozen=True)
class Result:
    name: str  # "<model> <version>" from the Manifest
    correct: int
    total: int
    per_label: list[LabelResult]
    misses: list[Miss]

    @property
    def accuracy(self) -> float:
        return self.correct / self.total


def load_dataset(path: Path) -> list[Example]:
    """The examples in a JSONL file; raises DatasetError with the file and line."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise DatasetError(f"{path}: cannot read: {exc}") from exc
    examples = []
    for number, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except ValueError as exc:
            raise DatasetError(f"{path}:{number}: not valid JSON") from exc
        text = item.get("text") if isinstance(item, dict) else None
        label = item.get("label") if isinstance(item, dict) else None
        if not (_filled(text) and _filled(label)):
            raise DatasetError(
                f'{path}:{number}: expected {{"text": "...", "label": "..."}} '
                "with non-empty strings"
            )
        examples.append(Example(number, text, label.strip()))
    labels = {example.label for example in examples}
    if len(labels) < 2:
        raise DatasetError(f"{path}: needs at least two different labels, found {sorted(labels)}")
    return examples


def labels_of(examples: list[Example]) -> list[str]:
    """The dataset's labels, sorted: the candidate labels for every text."""
    return sorted({example.label for example in examples})


def _filled(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def load_classifier(model_dir: Path) -> LoadedVersion:
    """The Model Version in model_dir, loaded the way the server loads it.

    Raises ModelFolderError for a broken folder, ValueError for a model that isn't a
    classifier (refused before its weights are loaded), and ModelLoadError when the
    weights or tokenizer can't be loaded.
    """
    manifest = load_manifest(model_dir)
    name = f"{manifest.model} {manifest.version}"
    if model_task(model_dir) != "classify":
        raise ValueError(
            f"{model_dir}: {name} is a language model; evaluate measures classifiers only"
        )
    try:
        classifier = ZeroShotClassifier(model_dir)
    except Exception as exc:  # broken weights, tokenizer, out of memory: as the updater does
        raise ModelLoadError(f"{model_dir}: cannot load {name}: {exc}") from exc
    return LoadedVersion(name, classifier)


def evaluate(version: LoadedVersion, examples: list[Example]) -> Result:
    """Classify every example against all labels of the dataset and count the hits."""
    labels = labels_of(examples)
    predicted: list[str] = []
    for start in range(0, len(examples), BATCH_SIZE):
        batch = examples[start : start + BATCH_SIZE]
        scores = version.classifier.classify([e.text for e in batch], labels, multi_label=False)
        predicted += [ranking[0].label for ranking in scores]
    misses = [
        Miss(example.line, example.label, guess)
        for example, guess in zip(examples, predicted, strict=True)
        if guess != example.label
    ]
    missed_lines = {miss.line for miss in misses}
    per_label = []
    for label in labels:
        of_label = [example for example in examples if example.label == label]
        wrong = sum(1 for example in of_label if example.line in missed_lines)
        per_label.append(LabelResult(label, len(of_label) - wrong, len(of_label)))
    return Result(version.name, len(examples) - len(misses), len(examples), per_label, misses)


def failures(result: Result, baseline: Result | None, min_accuracy: float | None) -> list[str]:
    """Why the new Model Version must not be assigned; empty when it passes."""
    reasons = []
    if baseline is not None and result.correct < baseline.correct:
        reasons.append(
            f"{result.correct}/{result.total} correct, fewer than the baseline "
            f"{baseline.name} with {baseline.correct}/{baseline.total}"
        )
    if min_accuracy is not None and result.accuracy < min_accuracy:
        reasons.append(f"accuracy {result.accuracy:.2f} is below the minimum {min_accuracy:.2f}")
    return reasons


def report(result: Result) -> str:
    """Accuracy overall and per label, and each miss by line number (never its text)."""
    lines = [f"{result.name}: accuracy {result.accuracy:.2f} ({result.correct}/{result.total})"]
    width = max(len(item.label) for item in result.per_label)
    lines += [
        f"  {item.label:<{width}}  {item.correct / item.total:.2f}  ({item.correct}/{item.total})"
        for item in result.per_label
    ]
    lines += [
        f"  line {miss.line}: expected {miss.expected}, got {miss.predicted}"
        for miss in result.misses
    ]
    return "\n".join(lines)
