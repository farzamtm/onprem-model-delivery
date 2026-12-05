"""The real text generation code path, with a tiny local language model and no network."""

import json
import shutil
from pathlib import Path

import pytest
import torch
from transformers import AutoTokenizer

from inference_server import generator as generator_module
from inference_server.generator import Message, PromptTooLongError, TextGenerator, finish_reason

CHAT = [Message("system", "summary please"), Message("user", "hello world invoice")]


@pytest.fixture(scope="module")
def generator(tiny_lm_dir: Path) -> TextGenerator:
    return TextGenerator(tiny_lm_dir)


def test_greedy_answers_are_repeatable(generator: TextGenerator, tiny_lm_dir: Path) -> None:
    first = generator.generate(CHAT, max_new_tokens=5, temperature=0.0)
    second = generator.generate(CHAT, max_new_tokens=5, temperature=0.0)

    assert first == second
    # The prompt is the chat template applied to both messages, plus the assistant opener.
    tokenizer = AutoTokenizer.from_pretrained(tiny_lm_dir, local_files_only=True)
    prompt = tokenizer.apply_chat_template(
        [{"role": m.role, "content": m.content} for m in CHAT],
        add_generation_prompt=True,
        tokenize=False,
    )
    assert prompt.endswith("<|im_start|>assistant\n")
    assert "hello world invoice" in prompt
    assert first.prompt_tokens == len(tokenizer(prompt)["input_ids"]) > 10
    assert 1 <= first.completion_tokens <= 5
    assert first.finish_reason in ("stop", "length")
    assert isinstance(first.text, str)


def test_sampling_stays_within_the_limit(generator: TextGenerator) -> None:
    torch.manual_seed(0)
    result = generator.generate(CHAT, max_new_tokens=3, temperature=1.5)
    assert 1 <= result.completion_tokens <= 3


def test_chat_longer_than_the_context_is_refused(generator: TextGenerator) -> None:
    """The tiny model has 128 positions: a long chat plus the answer doesn't fit."""
    long_chat = [Message("user", "hello world " * 40)]
    with pytest.raises(PromptTooLongError, match=r"exceeds the model's context of 128 tokens"):
        generator.generate(long_chat, max_new_tokens=5, temperature=0.0)


def test_model_without_end_of_sequence_token_is_refused(
    tiny_lm_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a stop token generation could never end on its own: refuse to load."""
    folder = tmp_path / "no-eos"
    shutil.copytree(tiny_lm_dir, folder)
    for name in ("config.json", "generation_config.json"):
        data = json.loads((folder / name).read_text())
        data.pop("eos_token_id", None)
        (folder / name).write_text(json.dumps(data))
    load_tokenizer = generator_module.AutoTokenizer.from_pretrained

    def tokenizer_without_eos(*args: object, **kwargs: object) -> object:
        tokenizer = load_tokenizer(*args, **kwargs)
        tokenizer.eos_token = None  # Qwen2Tokenizer would otherwise default to one
        return tokenizer

    monkeypatch.setattr(generator_module.AutoTokenizer, "from_pretrained", tokenizer_without_eos)

    with pytest.raises(ValueError, match="no end-of-sequence token"):
        TextGenerator(folder)


def test_finish_reason() -> None:
    eos = frozenset({1, 2})
    assert finish_reason([5, 6, 2], eos) == "stop"
    assert finish_reason([5, 6, 7], eos) == "length"
    assert finish_reason([], eos) == "length"


def test_model_without_chat_template_is_refused(tiny_lm_dir: Path, tmp_path: Path) -> None:
    folder = tmp_path / "no-template"
    shutil.copytree(tiny_lm_dir, folder)
    config = folder / "tokenizer_config.json"
    config.write_text(config.read_text().replace('"chat_template"', '"unused_template"'))
    (folder / "chat_template.jinja").unlink(missing_ok=True)

    with pytest.raises(ValueError, match="no chat template"):
        TextGenerator(folder)


def test_refuses_pickle_weights(tiny_lm_dir: Path, tmp_path: Path) -> None:
    """Without a safetensors file, loading fails instead of falling back to pickle."""
    folder = tmp_path / "pickle-only"
    shutil.copytree(tiny_lm_dir, folder)
    (folder / "model.safetensors").unlink()
    (folder / "pytorch_model.bin").write_bytes(b"pickle would run code here")

    with pytest.raises(OSError):
        TextGenerator(folder)
