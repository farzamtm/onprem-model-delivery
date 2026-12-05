# Inference Server

**Purpose:** a small Python web server on the customer's server that receives text, classifies it with the model and returns the result.

**Result:** the **Inference Server** (`inference/`), a FastAPI service that runs on the customer's server. It loads one Model Version from a local folder (the same folder layout the Model Hub serves) and classifies text with `facebook/bart-large-mnli`. Tested with the real 1.6 GB Model Version published on the Model Hub.

## How it works

```
customer's apps ──POST /v1/model/classifier + API Key──► Inference Server (on-prem)
                                                   1. is the API Key right?
                                                   2. is the request inside the limits?
                                                   3. classify with the loaded model
                                                   4. log counts and timing, never the text
                                                   ▼
                                         model folder: manifest.json + safetensors files
                                                   ▲
      in Docker: downloaded here from the Model Hub on first start
```

Example:

```text
POST /v1/model/classifier
{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."],
 "labels": ["technology", "finance", "sports"]}

→ {"model": "bart-large-mnli", "version": "v1",
   "results": [{"labels": [{"label": "finance", "score": 0.91}, ...]}]}
```

The caller chooses the labels (zero-shot classification), so one model fits any labelling need.

## Why it's built this way

| Decision | Why |
|---|---|
| **Its own project** (`inference/`) next to the hub | It runs on the customer's server, the hub runs on ours. Different dependencies (torch, transformers) and releases. |
| **Zero-shot with `bart-large-mnli`** | Already published on the Model Hub, the right size for the scenario, and any labels work. Decision: [ADR 0002](adr/0002-zero-shot-classification-api.md). |
| **Serving never goes online** | The customer's firewall blocks `huggingface.co`. Hugging Face libraries are switched offline (`HF_HUB_OFFLINE=1`) and the model loads with `local_files_only=True`. Every test runs with network connections blocked. Only the download step may reach the Model Hub, and nothing else ([ADR 0004](adr/0004-download-in-container-only-from-model-hub.md)). |
| **No code from models** | Weights load only from safetensors (`use_safetensors=True`), and code shipped with a model never runs (`trust_remote_code=False`). |
| **Model folder checked at startup** | `manifest.json` must be valid (same name, path and file-type rules as the Model Hub) and every listed file present with the right size; otherwise the server refuses to start with a clear message. A half-downloaded model, or one listing pickle files, can't be served. |
| **sha256 checked at download, not at every start** | Hashing 1.6 GB on every restart costs seconds; the download step checks each file once when it is downloaded. Decision: [ADR 0003](adr/0003-size-check-at-startup-checksums-at-download.md). |
| **Model loads in the background** | `/health` answers at once; `/ready` says 503 until the model is loaded. The Docker image (download on first start) and updates without downtime need this split. If loading fails, the server exits (code 3) so Docker restarts or reports it. |
| **API Key required, from `.env` or the environment** | The server won't start without one (at least 32 characters). It is compared in constant time and never logged. `.env` stays out of git; `.env.example` shows the settings; `--env-file` reads another file, and a relative `INFERENCE_MODEL_DIR` in it counts from that file's folder. Each service has its own `.env`, because the hub and the Inference Server run on different machines. |
| **`/ready` is open** | Docker and monitoring need it without a key. It names the loaded Model Version, which is not secret; everything else needs the API Key. |
| **Texts are never logged** | They are the customer's data. Logs hold counts and timings only. |
| **Request limits** | Max texts, characters and labels per request (`INFERENCE_MAX_*`), so one request can't use up memory or CPU. Beyond them: 422. |
| **CPU-only torch** | The GPU build is several GB larger; the Docker image stays smaller. |
| **One request at a time per model** | torch already uses all CPU cores for one request, and the pipeline isn't documented as thread-safe. A request waits while the model is busy, at most `INFERENCE_BUSY_TIMEOUT_SECONDS` (30), then gets 503 with `Retry-After` (half the wait limit). Requests aren't served in arrival order, so under load some get 503 and retry. A waiting request holds a worker thread for at most the wait limit; status checks and authentication don't need one. |

## How to run it

See [inference/README.md](../inference/README.md). In short:

```bash
cd inference
uv sync
cp .env.example .env     # set INFERENCE_API_KEY and INFERENCE_MODEL_DIR
uv run inference-server serve --port 8000
```

## API documentation

- **In the repo:** [inference/docs/openapi.json](../inference/docs/openapi.json). A test fails if it differs from the code.
- **Interactive:** `/docs` and `/redoc` with `INFERENCE_API_DOCS=true` (off by default).
- **Short table:** the *API* section of [inference/README.md](../inference/README.md).

## Proof that it works

Run on a MacBook (CPU only) against the real `bart-large-mnli` Model Version published on the Model Hub (`hub/data/models/bart-large-mnli/v1`), with the API Key in `inference/.env`.

```text
Start without API Key                 refused, exit 1: "INFERENCE_API_KEY: Field required
                                      (settings file /…/onprem-model-delivery/.env: not found)"
Relative INFERENCE_MODEL_DIR in .env   ../hub/data/models/bart-large-mnli/v1 works when started from
                                      inference/, the repo root (--env-file inference/.env) or /tmp
Start with a folder without Manifest  refused, exit 1: "not a Model Version folder"
Manifest listing pytorch_model.bin    refused, exit 1: "file type not allowed: 'pytorch_model.bin'"
Broken weights (valid Manifest)       logged "failed to load … stopping the server", exit 3

/ready while loading                  503, then 200 {"status":"ready","model":"bart-large-mnli","version":"v1"}
Model load time                       0.3 s (safetensors are memory-mapped)

No key / wrong key                    401 / 401
/v1/model                             200 bart-large-mnli v1, 6 files, 1,632,149,330 bytes, ready
Classify "graphics card … 4K games"   technology 0.985, sports 0.011, finance 0.005
Classify "invoice … overdue"          finance 0.910, technology 0.073, sports 0.017
Multi-label "delivery late, damaged"  shipping 0.995, complaint 0.903, praise 0.0001
Speed                                 first request 3.0 s (warm-up), then 0.23 s per text with 3 labels

Duplicate labels / 17 texts / 2001-character text   422 / 422 / 422
/docs                                 404 (off by default)
Network sockets of the server         only its own listening port 127.0.0.1:8000
Server log                            no texts, no API Key
```

Also: 86 automated tests with 100% line and branch coverage on Python 3.12 and 3.13. They use a tiny random BART model (about 50 KB) built inside the test, so the real loading and classification code is tested without any download. `pip-audit` finds no known vulnerabilities.

## Limits and next steps

- **Docker:** done, the image holds no model and downloads it on first start; see [docker-model-download.md](docker-model-download.md).
- **Updates without downtime:** done, the new Model Version loads in the background next to the old one, then the server switches; see [zero-downtime-updates.md](zero-downtime-updates.md). The loading/ready split prepared this.
- **Throughput:** one request at a time per container. For more, run several containers and share the CPU between them ([overview.md](overview.md#several-containers-on-one-on-prem-server)).
- **Fixed-label models** would be faster per text; see ADR 0002.
- **One API Key for all applications** of a customer: a leak exposes all of them. Next step: one named, hashed, individually revocable API Key per application.
- **Rate limits:** none yet; a limit per API Key with `429` and `Retry-After` would stop one application from using up the model for the others.
