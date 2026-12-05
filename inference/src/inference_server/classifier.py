"""Zero-shot text classification with a Hugging Face model from a local folder.

Zero-shot means the caller names the candidate labels in each request; the model
(an NLI model such as bart-large-mnli) scores how well each label fits each text.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal, Protocol

from transformers import AutoModelForSequenceClassification, AutoTokenizer, pipeline


@dataclass(frozen=True)
class LabelScore:
    label: str
    score: float


class Classifier(Protocol):
    task: ClassVar[Literal["classify"]]

    def classify(
        self, texts: list[str], labels: list[str], multi_label: bool
    ) -> list[list[LabelScore]]:
        """For each text, every label with its score, best first."""
        ...  # pragma: no cover


class ZeroShotClassifier:
    task: ClassVar[Literal["classify"]] = "classify"

    def __init__(self, model_dir: Path) -> None:
        """Load tokenizer and weights from model_dir only.

        Never downloads (local_files_only, plus HF_HUB_OFFLINE set in __init__.py),
        loads weights only from safetensors (pickle files can run code), and never
        runs Python code that ships with a model (trust_remote_code=False).
        """
        tokenizer = AutoTokenizer.from_pretrained(
            model_dir, local_files_only=True, trust_remote_code=False
        )
        model = AutoModelForSequenceClassification.from_pretrained(
            model_dir, local_files_only=True, use_safetensors=True, trust_remote_code=False
        )
        model.eval()
        # Not thread-safe on its own: ModelSlot.use() lets one request at a time in.
        self._pipeline = pipeline(
            "zero-shot-classification", model=model, tokenizer=tokenizer, device="cpu"
        )

    def classify(
        self, texts: list[str], labels: list[str], multi_label: bool
    ) -> list[list[LabelScore]]:
        outputs = self._pipeline(texts, candidate_labels=labels, multi_label=multi_label)
        return [
            [
                LabelScore(label, float(score))
                for label, score in zip(out["labels"], out["scores"], strict=True)
            ]
            for out in outputs
        ]
