# AGENTS.md: Inference Server (`inference/`)

The root `AGENTS.md` holds the hard rules (only the Model Hub, no redirects, offline serving, no customer texts in logs), the commit checks and the release labels. This file adds what you only learn by reading across files. Usage, settings and API: `README.md`.

## Rules copied from the Model Hub

- **Manifest rules:** `src/inference_server/manifest.py` repeats the hub's `names.py` and `manifest.py`. `tests/test_hub_rules.py` loads the hub's files from `../hub` and fails when the two drift, so a rule change lands in both projects in one PR. Deliberate extras here: at least one `.safetensors` file (`check_weights`), no symlinks leaving the folder, no empty file list.
- **`/assigned` contract:** `{model, version | null, assigned_at | null}` (`../hub/src/model_hub/api.py`). The client raises if `model` doesn't match; a 404 means "refused", not "nothing assigned" (`download.py:204-240`).
- **`tests/fake_hub.py`** imitates the hub's file API. When the hub's responses change, change the fake with them.
- **`logs.py`** differs from the hub's only in names and docstrings. Change both.

## Tests

- **HTTP client is `httpx2`** (not `httpx`). Tests inject `httpx2.MockTransport` through the `transport` / `hub_transport` arguments of `api.py` and `updater.py`.
- **Autouse fixtures** (`tests/conftest.py`): `no_network` patches `socket.connect`; `clean_env` removes every `INFERENCE_*` variable and changes into `tmp_path`.
- **Reuse before writing new setup:** `write_manifest`, `publish`, `fake_model_dir` (valid Manifest, not loadable), session-scoped `tiny_model_dir` (tiny BART) and `tiny_lm_dir` (tiny Qwen2), both built locally without network, `FakeClassifier` / `FakeGenerator` (pass as `loader=`), `wait_loaded`, `blocked_loader`.
- **Failure injection** lives in `FakeHub`'s knobs (`statuses`, `fail_paths`, `cut_once`, `reset_once`, `corrupt`, `corrupt_once`, `ignore_range`, `redirect_to`, `assigned`, …); add a knob there for a new failure case.
- **`HF_HUB_OFFLINE`** is set in `__init__.py` before anything imports `huggingface_hub`; `tests/test_offline.py` guards it. Keep new imports of transformers or huggingface_hub below that point.

## Model lifecycle

- **Task from the model:** `engines.py` reads the Model Version's `config.json` to choose classify or generate. The other endpoint answers 409.
- **One request at a time:** `ModelSlot` holds a lock (`model.py`). A request waits up to `busy_timeout_seconds`, then gets 503 with `Retry-After`. A request keeps the slot it read at its start, even if the updater switches meanwhile.
- **Load failure at startup** exits with code 3 via `os._exit` (`model.py:34-46`); tests pass `on_load_failure` instead.
- **Exit codes** Docker restarts on: 3 (load failed), 4 (download worth retrying), 5 (needs a person, e.g. wrong Customer Token). `evaluate` (our side, never in the container's start) uses 6 for a Model Version that fails the check, so it can't be mistaken for one of these.
- **Files on the volume, all hidden next to `<name>/<version>`:** `.<v>.lock`, `.<v>.partial` (resumed on restart), `.<v>.sha256-failed` (not downloaded again), `.<v>.load-failed`, and the pointer `.current`, replaced in one step and written before the switch. A version folder exists only when complete; an incomplete existing folder is never deleted.
- **Updater:** refuses a version whose task differs from the running one until restart (`updater.py:297-304`); after a switch it deletes only versions `versions_on_volume` recognises. Two models are in memory during a switch.

## API

- `/v1/model/classifier` and `/v1/model/generative` are sync `def` handlers, so model calls run in the threadpool and leave the event loop free; `authenticate` is async.
- `/docs`, `/redoc` and `/openapi.json` are all off unless `INFERENCE_API_DOCS` is set.
- A new request limit goes in `config.py` next to the others, with a bound.

## Docker

The image runs read-only with `/tmp` as tmpfs, so `HF_HOME` and `XDG_CACHE_HOME` point into `/tmp`, and uid 10001 owns `/models`. `compose.yaml` reads the Customer Token from a Docker secret; an empty `INFERENCE_MODEL_VERSION` means "follow the Assigned Version". The health check uses `/ready`; `INFERENCE_START_PERIOD` must cover the first download.
