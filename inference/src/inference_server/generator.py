"""Text generation with a Hugging Face causal language model from a local folder (Stage 3.5).

The caller sends a chat (system, user and assistant messages); the model's own chat
template turns it into the prompt, and the model writes the assistant's next message.
Greedy decoding by default (temperature 0), so the same request gives the same answer.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Literal, Protocol

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer, GenerationConfig

Role = Literal["system", "user", "assistant"]
FinishReason = Literal["stop", "length"]


@dataclass(frozen=True)
class Message:
    role: Role
    content: str


@dataclass(frozen=True)
class Generation:
    text: str
    prompt_tokens: int
    completion_tokens: int
    finish_reason: FinishReason  # "stop": the model ended its answer; "length": cut off


class PromptTooLongError(ValueError):
    """The chat plus the requested answer length doesn't fit the model's context window."""

    def __init__(self, prompt_tokens: int, max_new_tokens: int, context: int) -> None:
        super().__init__(
            f"the chat is {prompt_tokens} tokens; with max_new_tokens={max_new_tokens} that "
            f"exceeds the model's context of {context} tokens"
        )


class Generator(Protocol):
    task: ClassVar[Literal["generate"]]

    def generate(
        self, messages: list[Message], max_new_tokens: int, temperature: float
    ) -> Generation:
        """The assistant's next message after `messages`."""
        ...  # pragma: no cover


class TextGenerator:
    task: ClassVar[Literal["generate"]] = "generate"

    def __init__(self, model_dir: Path) -> None:
        """Load tokenizer and weights from model_dir only.

        Same rules as the classifier: never downloads (local_files_only, plus
        HF_HUB_OFFLINE set in __init__.py), weights only from safetensors, and never runs
        Python code that ships with a model (trust_remote_code=False). The chat template
        is a Jinja template from tokenizer_config.json; transformers renders it in a
        sandbox, so it can't run code either. Weights load in the dtype the model was
        saved in (bfloat16 for most LLMs: half the memory of float32, and faster on CPU).
        """
        tokenizer = AutoTokenizer.from_pretrained(
            model_dir, local_files_only=True, trust_remote_code=False
        )
        if not tokenizer.chat_template:
            raise ValueError(f"{model_dir}: the tokenizer has no chat template")
        model = AutoModelForCausalLM.from_pretrained(
            model_dir,
            local_files_only=True,
            use_safetensors=True,
            trust_remote_code=False,
            dtype="auto",
        )
        model.eval()
        defaults = model.generation_config
        eos = defaults.eos_token_id if defaults.eos_token_id is not None else tokenizer.eos_token_id
        if eos is None or eos == []:
            raise ValueError(f"{model_dir}: the model has no end-of-sequence token")
        self._eos_ids = frozenset([eos] if isinstance(eos, int) else eos)
        # Prompt plus answer must fit the positions the model was trained for.
        self._context: int | None = getattr(model.config, "max_position_embeddings", None)
        self._defaults = defaults
        self._pad_id = (
            tokenizer.pad_token_id if tokenizer.pad_token_id is not None else min(self._eos_ids)
        )
        self._tokenizer = tokenizer
        # Not thread-safe on its own: ModelSlot.use() lets one request at a time in.
        self._model = model

    def generate(
        self, messages: list[Message], max_new_tokens: int, temperature: float
    ) -> Generation:
        inputs = self._tokenizer.apply_chat_template(
            [{"role": m.role, "content": m.content} for m in messages],
            add_generation_prompt=True,
            return_tensors="pt",
            return_dict=True,
        )
        prompt_tokens = int(inputs["input_ids"].shape[1])
        if self._context is not None and prompt_tokens + max_new_tokens > self._context:
            raise PromptTooLongError(prompt_tokens, max_new_tokens, self._context)
        with torch.inference_mode():
            output = self._model.generate(
                **inputs, generation_config=self._config(max_new_tokens, temperature)
            )
        new_token_ids = output[0][prompt_tokens:].tolist()
        return Generation(
            text=self._tokenizer.decode(new_token_ids, skip_special_tokens=True),
            prompt_tokens=prompt_tokens,
            completion_tokens=len(new_token_ids),
            finish_reason=finish_reason(new_token_ids, self._eos_ids),
        )

    def _config(self, max_new_tokens: int, temperature: float) -> GenerationConfig:
        """Only the settings we choose, plus the model's stop tokens and repetition penalty.

        Built fresh instead of changing the model's defaults, which often enable sampling.
        """
        sampling: dict[str, object] = {"do_sample": False}
        if temperature > 0:
            sampling = {
                "do_sample": True,
                "temperature": temperature,
                "top_p": self._defaults.top_p,
                "top_k": self._defaults.top_k,
            }
        return GenerationConfig(
            max_new_tokens=max_new_tokens,
            eos_token_id=sorted(self._eos_ids),
            pad_token_id=self._pad_id,
            repetition_penalty=self._defaults.repetition_penalty,
            **sampling,
        )


def finish_reason(new_tokens: list[int], eos_ids: frozenset[int]) -> FinishReason:
    """ "stop" if the model ended with a stop token, else "length" (cut off at max_new_tokens).

    generate() stops only at a stop token or at max_new_tokens, so these are the two cases.
    """
    return "stop" if new_tokens and new_tokens[-1] in eos_ids else "length"
