from pathlib import Path

import pytest

from inference_server.classifier import ZeroShotClassifier
from inference_server.engines import load_engine
from inference_server.generator import TextGenerator


def test_language_model_gets_the_generator(tiny_lm_dir: Path) -> None:
    engine = load_engine(tiny_lm_dir)
    assert isinstance(engine, TextGenerator)
    assert engine.task == "generate"


def test_classification_model_gets_the_classifier(tiny_model_dir: Path) -> None:
    engine = load_engine(tiny_model_dir)
    assert isinstance(engine, ZeroShotClassifier)
    assert engine.task == "classify"


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ('{"architectures": ["BertModel"]}', r"unsupported model architecture \['BertModel'\]"),
        ('{"model_type": "bart"}', "unsupported model architecture none"),
        ('{"architectures": "BartForSequenceClassification"}', "architecture none"),
        ('{"architectures": [1, "Foo"]}', r"\['Foo'\]"),
        ("[]", "architecture none"),
        ("not json", r"cannot read config\.json"),
    ],
)
def test_unknown_models_are_refused(tmp_path: Path, config: str, message: str) -> None:
    (tmp_path / "config.json").write_text(config)
    with pytest.raises(ValueError, match=message):
        load_engine(tmp_path)


def test_missing_config_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"cannot read config\.json"):
        load_engine(tmp_path)
