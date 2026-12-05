"""Which engine answers with a Model Version: decided by the model's own config.json.

An Inference Server serves one Model Version at a time. A classification model (an
NLI model like bart-large-mnli) answers /v1/model/classifier; a causal language model (like
Qwen2.5-Instruct) answers /v1/model/generative. The architecture in config.json, written by
save_pretrained(), says which one it is, so the Manifest format and the Model Hub
need no change, and the updater can switch to a Model Version of either kind.
"""

import json
from pathlib import Path
from typing import Literal

from inference_server.classifier import Classifier, ZeroShotClassifier
from inference_server.generator import Generator, TextGenerator

Engine = Classifier | Generator
Task = Literal["classify", "generate"]
ENDPOINTS: dict[Task, str] = {
    "classify": "/v1/model/classifier",
    "generate": "/v1/model/generative",
}


def load_engine(model_dir: Path) -> Engine:
    """The engine for the model in model_dir; raises ValueError for an unknown kind."""
    if model_task(model_dir) == "generate":
        return TextGenerator(model_dir)
    return ZeroShotClassifier(model_dir)


def model_task(model_dir: Path) -> Task:
    """What the model in model_dir does, read from config.json without loading weights.

    Raises ValueError for an unreadable config.json or an unknown architecture.
    """
    architectures = _architectures(model_dir)
    if any(a.endswith("ForCausalLM") for a in architectures):
        return "generate"
    if any(a.endswith("ForSequenceClassification") for a in architectures):
        return "classify"
    raise ValueError(
        f"{model_dir}: unsupported model architecture {architectures or 'none'}; "
        "expected a ...ForSequenceClassification (classify) or ...ForCausalLM (generate) model"
    )


def _architectures(model_dir: Path) -> list[str]:
    try:
        config = json.loads((model_dir / "config.json").read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"{model_dir}: cannot read config.json: {exc}") from exc
    architectures = config.get("architectures") if isinstance(config, dict) else None
    if not isinstance(architectures, list):
        return []
    return [a for a in architectures if isinstance(a, str)]
