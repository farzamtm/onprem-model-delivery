import hashlib
import json
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from inference_server.classifier import LabelScore
from inference_server.generator import Generation, Message
from inference_server.model import ModelSlot, Status

API_KEY = "test-key-" + "k" * 32
AUTH = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that opens a network connection (the customer's firewall would)."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No INFERENCE_* settings from the developer's shell or a .env file leak into tests."""
    import os

    for name in list(os.environ):
        if name.startswith("INFERENCE_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


def write_manifest(
    folder: Path,
    model: str = "demo-model",
    version: str = "v1",
    created_at: str = "2026-12-01T12:00:00Z",
) -> None:
    """Write a Manifest like `model-hub publish` does, for every file in folder."""
    files = [
        {
            "path": p.relative_to(folder).as_posix(),
            "size": p.stat().st_size,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    ]
    manifest = {
        "model": model,
        "version": version,
        "created_at": created_at,
        "files": files,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest))


def publish(tmp_path: Path, version: str, model: str = "demo-model") -> Path:
    """A Model Version as published on the (fake) Model Hub, with placeholder files."""
    folder = tmp_path / "hub" / model / version
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"version": version}))
    (folder / "model.safetensors").write_bytes(version.encode() * 64)
    write_manifest(folder, model=model, version=version)
    return folder


@pytest.fixture
def fake_model_dir(tmp_path: Path) -> Path:
    """A Model Version folder with placeholder files (not loadable as a real model)."""
    folder = tmp_path / "models" / "demo-model" / "v1"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")
    (folder / "model.safetensors").write_bytes(b"\0" * 64)
    write_manifest(folder)
    return folder


@pytest.fixture(scope="session")
def tiny_model_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A real, tiny (about 50 KB) random-weight BART NLI model with a Manifest.

    Built locally so tests never download anything. Its scores are meaningless; it
    exercises the real loading and classification code.
    """
    from tokenizers import Tokenizer, models, pre_tokenizers, processors
    from transformers import BartConfig, BartForSequenceClassification, PreTrainedTokenizerFast

    folder = tmp_path_factory.mktemp("tiny-nli") / "v1"
    words = ["<s>", "<pad>", "</s>", "<unk>", "this", "example", "is", "about", "sports", "cooking"]
    tokenizer = Tokenizer(models.WordLevel({w: i for i, w in enumerate(words)}, unk_token="<unk>"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer.post_processor = processors.TemplateProcessing(
        single="<s> $A </s>",
        pair="<s> $A </s> </s> $B </s>",
        special_tokens=[("<s>", 0), ("</s>", 2)],
    )
    PreTrainedTokenizerFast(
        tokenizer_object=tokenizer,
        bos_token="<s>",
        eos_token="</s>",
        pad_token="<pad>",
        unk_token="<unk>",
    ).save_pretrained(folder)
    config = BartConfig(
        vocab_size=len(words),
        d_model=16,
        encoder_layers=1,
        decoder_layers=1,
        encoder_attention_heads=2,
        decoder_attention_heads=2,
        encoder_ffn_dim=32,
        decoder_ffn_dim=32,
        max_position_embeddings=64,
        pad_token_id=1,
        bos_token_id=0,
        eos_token_id=2,
        decoder_start_token_id=2,
        id2label={0: "contradiction", 1: "neutral", 2: "entailment"},
        label2id={"contradiction": 0, "neutral": 1, "entailment": 2},
    )
    BartForSequenceClassification(config).save_pretrained(folder)
    write_manifest(folder, model="tiny-nli")
    return folder


class FakeClassifier:
    """Scores labels by their position: the first label wins. Records every call."""

    task = "classify"

    def __init__(self, _model_dir: Path | None = None) -> None:
        self.calls: list[tuple[list[str], list[str], bool]] = []

    def classify(
        self, texts: list[str], labels: list[str], multi_label: bool
    ) -> list[list[LabelScore]]:
        self.calls.append((texts, labels, multi_label))
        n = len(labels)
        return [[LabelScore(label, (n - i) / n) for i, label in enumerate(labels)] for _ in texts]


class FakeGenerator:
    """Answers with the last message reversed. Records every call."""

    task = "generate"

    def __init__(self, _model_dir: Path | None = None) -> None:
        self.calls: list[tuple[list[Message], int, float]] = []

    def generate(
        self, messages: list[Message], max_new_tokens: int, temperature: float
    ) -> Generation:
        self.calls.append((messages, max_new_tokens, temperature))
        return Generation(messages[-1].content[::-1], 7, 3, "stop")


@pytest.fixture(scope="session")
def tiny_lm_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A real, tiny random-weight Qwen2 causal language model with a chat template.

    Built locally so tests never download anything. Its answers are random tokens; it
    exercises the real loading, chat template and generation code.
    """
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
    from transformers import PreTrainedTokenizerFast, Qwen2Config, Qwen2ForCausalLM

    folder = tmp_path_factory.mktemp("tiny-lm") / "v1"
    # Byte-level BPE like Qwen's own tokenizer (Qwen2Tokenizer expects one), trained here
    # on a few words: the byte alphabet plus some merges, about 300 tokens.
    tokenizer = Tokenizer(models.BPE())
    tokenizer.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tokenizer.decoder = decoders.ByteLevel()
    specials = ["<|endoftext|>", "<|im_start|>", "<|im_end|>"]
    trainer = trainers.BpeTrainer(
        vocab_size=300,
        special_tokens=specials,
        initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
    )
    tokenizer.train_from_iterator(
        ["system user assistant hello world please pay the invoice summary"] * 10, trainer
    )
    PreTrainedTokenizerFast(
        tokenizer_object=tokenizer,
        eos_token="<|im_end|>",
        pad_token="<|endoftext|>",
        chat_template=(
            "{% for m in messages %}<|im_start|>{{ m.role }}\n{{ m.content }}<|im_end|>\n"
            "{% endfor %}{% if add_generation_prompt %}<|im_start|>assistant\n{% endif %}"
        ),
    ).save_pretrained(folder)
    vocab_size = tokenizer.get_vocab_size()
    config = Qwen2Config(
        vocab_size=vocab_size,
        hidden_size=16,
        intermediate_size=32,
        num_hidden_layers=1,
        num_attention_heads=2,
        num_key_value_heads=1,
        max_position_embeddings=128,
        eos_token_id=tokenizer.token_to_id("<|im_end|>"),
        pad_token_id=tokenizer.token_to_id("<|endoftext|>"),
        tie_word_embeddings=True,
    )
    Qwen2ForCausalLM(config).save_pretrained(folder)
    write_manifest(folder, model="tiny-lm")
    return folder


def wait_loaded(slot: ModelSlot, timeout: float = 5.0) -> Status:
    """Wait until the slot has finished loading (ready or failed)."""
    import time

    deadline = time.monotonic() + timeout
    while slot.status is Status.LOADING and time.monotonic() < deadline:
        time.sleep(0.01)
    return slot.status


@pytest.fixture
def blocked_loader() -> Iterator[tuple[object, object]]:
    """A loader that waits until released, to observe the 'loading' state."""
    import threading

    release = threading.Event()

    def loader(model_dir: Path) -> FakeClassifier:
        release.wait(5)
        return FakeClassifier(model_dir)

    yield loader, release
    release.set()
