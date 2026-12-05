---
status: accepted
---

# A language model is a Model Version like any other; its config.json decides the endpoint

> **Update (inference-server 0.6.0):** the endpoints were renamed: `/v1/classify` → `/v1/model/classifier`, `/v1/generate` → `/v1/model/generative`. The decision below is unchanged; the old paths in its text are kept as written.

The Inference Server can serve a causal language model (Qwen2.5-0.5B-Instruct as the example) as well as the zero-shot classifier (ADR 0002). A language model is published, assigned, downloaded, checked and switched exactly like any other Model Version. The server loads the engine that fits the model: the architecture in the model's `config.json` (written by `save_pretrained()`) decides. `…ForCausalLM` gets the text generator and `POST /v1/generate`; `…ForSequenceClassification` gets the classifier and `/v1/classify`. The endpoint that doesn't fit answers 409, and an unknown architecture fails to load. One Inference Server serves one Model Version, so one kind at a time.

`/v1/generate` takes a chat (`system`/`user`/`assistant` messages) and returns the next assistant message, `finish_reason` and token counts. The model's own chat template builds the prompt. Decoding is greedy by default (`temperature: 0`), so the same request gives the same answer.

## Why

- **Nothing new on the delivery path.** The Model Hub, the Manifest, the sha256 checks, the one-domain download and the updater don't know or care what kind of model a Model Version is. A language model only adds an engine and an endpoint. Switching to a new LLM version has no downtime, as in ADR 0006.
- **The model says what it is.** `config.json` is part of every Hugging Face model folder and already in the Manifest. Reading the architecture there needs no new Manifest field, so the Model Hub and its format stay unchanged, and nothing can disagree with the weights.
- **Same safety rules.** Weights load only from safetensors, never with `trust_remote_code`, and only from the local folder. Qwen2 is built into transformers, so no model code is needed. The chat template is Jinja from `tokenizer_config.json`, which transformers renders in a sandbox.
- **Qwen2.5-0.5B-Instruct:** Apache-2.0, 988 MB of safetensors (within the targeted 500 MB–12 GB), a standard architecture, and fast enough on CPU. In bfloat16, its saved dtype, it does about 5 tokens/s inside Docker on a MacBook and 32 natively. Two copies fit in memory during a switch. Larger Qwen2.5 or Llama-style models use the same code; only memory and speed change.
- **Greedy by default:** repeatable answers are easier to test and explain to a customer. Sampling is opt-in per request.

## Considered options

- **A field in the Manifest for the task:** explicit, but it changes the Model Hub's format and publish step, and it could contradict the weights. The architecture is already there.
- **One endpoint per model name, or both engines in one server:** a server would hold two models, with twice the memory and two update paths. Running a second container per model kind is simpler and matches how the customer runs models today.
- **An OpenAI-compatible API (`/v1/chat/completions`):** familiar to clients, but a much larger contract (streaming, tools, many parameters) than this task needs. The request shape is close enough to add it later.
- **A dedicated LLM server (vLLM, TGI, llama.cpp):** much faster, with batching and streaming, but they mean another image with its own model loading. That would break "one image, models only from our Model Hub, safetensors only", and they need a GPU (vLLM, TGI) or another weight format (llama.cpp's GGUF). It's the right next step when throughput matters.

## Consequences

- **Slow on CPU, one request at a time:** a 20-token answer takes 4–5 s in Docker on a MacBook. A request waits for the one before it up to `INFERENCE_BUSY_TIMEOUT_SECONDS`, then gets 503 with `Retry-After`. More throughput needs a GPU image or several containers.
- **No streaming:** the client gets the whole answer at once. Server-sent events would be the next step for long answers.
- **Limits protect the server:** messages per request, characters per message, and `max_new_tokens` (default 256, at most 4096) are capped by `INFERENCE_MAX_*` settings. A chat that doesn't fit the model's context window together with `max_new_tokens` gets 422. A model without an end-of-sequence token fails to load, because its answers could never end on their own.
- **Changing a customer from a classifier to a language model is a different model name, not a new version.** Their applications call another endpoint, so it's a deployment decision, not an automatic update. The updater enforces this: a new version that loads as another kind than the served one is not switched to (logged as an error, skipped until restart).
- **Messages and answers are never logged,** only counts and timings, like texts in `/v1/classify`.
