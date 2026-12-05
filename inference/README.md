# Inference Server (Stages 2, 3 and 3.5)

The web service that runs **on the customer's server**. It loads one Model Version from a
local folder and, depending on the model, classifies text (`/v1/model/classifier`, an NLI model such as
bart-large-mnli) or writes chat answers (`/v1/model/generative`, a language model such as
Qwen2.5-Instruct) for the customer's own applications.
What was built and why, with proof: [docs/task2-inference-server.md](../docs/task2-inference-server.md)
(the server), [docs/task3-docker.md](../docs/task3-docker.md) (the Docker image that downloads
the model on start) and [docs/task35-zero-downtime-updates.md](../docs/task35-zero-downtime-updates.md)
(switching to a new Model Version without downtime).
How it fits together, trade-offs and next steps (German, Stage 4): [docs/task4-presentation.md](../docs/task4-presentation.md), slides in [slides/](../slides/).

```
customer's apps ──POST /v1/model/classifier + API Key──► Inference Server (this service)
                                                   │ loads the Model Version from a folder,
                                                   │ serves offline
                                                   ▼
                                         <model-dir>/manifest.json + safetensors files
                                                   ▲
                    on start, if missing: downloaded from the Model Hub, every sha256 checked
                    (inference-server fetch / serve --fetch; the only network access)
                    while serving: asks the Model Hub for the Assigned Version, downloads a new
                    one next to it and switches without downtime (unless a version is pinned)
```

## Quick start (local)

Requirements: [uv](https://docs.astral.sh/uv/). Needs a Model Version folder, e.g. the one
published with the Model Hub in `../hub/data/models/bart-large-mnli/v1` (see `../hub/README.md`).

```bash
cd inference
uv sync
cp .env.example .env      # then set INFERENCE_API_KEY and INFERENCE_MODEL_DIR
uv run inference-server serve --port 8000
```

The server answers `/health` at once and loads the model in the background; `/ready`
returns 200 when it can classify. If loading fails, the server logs why and exits with
code 3, so Docker restarts it or reports it instead of keeping a server that can't classify.

```bash
K=<your API Key>
curl http://127.0.0.1:8000/ready
curl -H "Authorization: Bearer $K" http://127.0.0.1:8000/v1/model
curl -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"texts": ["Our invoice is overdue."], "labels": ["finance", "sports"]}' \
  http://127.0.0.1:8000/v1/model/classifier
```

## Docker (Stage 3)

The image (`ghcr.io/<owner>/inference-server:<version>`, published on every release) holds no
model. On start it looks for the configured Model Version in the `/models`
volume; if it's missing, it downloads it from the Model Hub, checks every sha256, and then serves.
Later starts find it there and download nothing.

```bash
mkdir -p secrets && printf '%s' "<Customer Token>" > secrets/hub_token   # Docker secret, not in git
export INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
INFERENCE_HUB_URL=https://models.example.com docker compose up -d
docker compose logs -f inference      # downloading … every sha256 matches … model ready
```

- **Volume:** `models` → `/models/<name>/<version>`. Files arrive in a hidden partial folder and are
  renamed into place only when every checksum matches, so a half-downloaded model is never served.
- **Interrupted download:** a lost connection is retried with backoff (5 attempts per request);
  a stopped or crashed container resumes where it ended on the next start (HTTP Range).
  `docker stop` ends a running download at once (exit code 143); compose runs a tiny init
  (`init: true`) as PID 1, and the server also handles SIGTERM itself.
- **Exit codes:** `1` bad settings or model folder · `3` model failed to load · `4` download
  failed, worth retrying (Model Hub unreachable or answering 5xx; the next start resumes) ·
  `5` download failed, needs a person (wrong Customer Token, unknown Model Version, redirect,
  bad Manifest, sha256 mismatch, broken model folder, volume full, read-only or owned by another
  user). `restart: unless-stopped` restarts both,
  waiting up to a minute in between, so a fixed token or a newly published Model Version is
  picked up without touching the container.
- **sha256 mismatch:** a file whose checksum doesn't match is discarded and downloaded once more.
  If it fails again, the Model Hub's file is wrong: the server writes
  `/models/<name>/.<version>.sha256-failed` and later starts stop at once instead of downloading
  gigabytes on every restart. Once the Model Hub is fixed, delete that file.
- **First start and the healthcheck:** `/ready` says 503 until the model is downloaded and
  loaded. Failed checks don't count during the start period (`INFERENCE_START_PERIOD`, default
  `30m`), which must cover the first download: **model size ÷ link speed, plus a margin**. For
  example 12 GB at 50 Mbit/s: 12 × 8,000 Mbit ÷ 50 Mbit/s ≈ 1,920 s ≈ 32 min → set `45m`. Too short
  and the container shows *unhealthy* while it is still downloading; plain Docker leaves it alone,
  but monitoring alarms and orchestrators (Swarm, Kubernetes) would restart it.
- **Two containers on one volume:** a lock file makes the second wait for the first download,
  then use it.
- **Locally against the Model Hub from `../hub`:** `docker compose --profile local-hub up` with
  `INFERENCE_HUB_ALLOW_HTTP=true`. Full checks: `scripts/e2e_task3.sh <model-folder>` (download on
  start) and `scripts/e2e_task35.sh <model-folder>` (updates without downtime).

## Updates without downtime (Stage 3.5)

Leave `INFERENCE_MODEL_VERSION` (and `INFERENCE_MODEL_DIR`) unset and the server follows the
**Assigned Version** we set for the customer on the Model Hub (`model-hub assign`, see
[hub/README.md](../hub/README.md#assigning-model-versions)):

```
every INFERENCE_UPDATE_INTERVAL_SECONDS (300):
  GET /v1/models/<name>/assigned ──► same as served? nothing to do
                                     new version?   download it next to the running one
                                                    (/models/<name>/<new>, sha256 checked),
                                                    load it while the old one keeps answering,
                                                    write /models/<name>/.current, switch in one step,
                                                    delete versions other than the new and the replaced one
```

- **First start:** no `.current` on the volume yet, so the server asks for the Assigned Version and
  downloads it. Nothing assigned: exit code 5 with "assign one … or set INFERENCE_MODEL_VERSION".
- **Restarts** serve the version in `.current` without contacting the Model Hub, then the updater
  checks at once, so a change made while the server was down is picked up.
- **Upgrading a pinned Stage 3 server:** remove `INFERENCE_MODEL_VERSION`. Without `.current` but
  with Model Versions on the volume, the server starts on the newest of them (by the Manifest's
  `created_at`), offline, and then switches to the Assigned Version.
- **Rollback:** assign the replaced version again. It's still on the volume, so it's only loaded.
- **Memory:** during a switch both Model Versions are in memory, and loading slows requests
  (they share the CPU). Plan the container's memory limit for **twice the model**.
- **When something fails** (Model Hub unreachable, download refused, loading fails), the server
  keeps answering with the version it has and logs why. A cut-off download resumes at the next
  check; a version that failed for a reason a retry won't fix is skipped until the server restarts.
  If loading kills the process (out of memory), the restarted server finds
  `/models/<name>/.<version>.load-failed` and doesn't try that version again; delete the file
  after giving the container more memory.
- **Same kind only:** a new version that is another kind of model than the served one (a language
  model replacing a classifier) is not switched to, because callers use the other endpoint.
- **Pin a version** with `INFERENCE_MODEL_VERSION` to opt out: then the server never asks and
  never switches.

## Check a Model Version before assigning it

A version that loads but classifies worse would still reach every server of the customer at
their next check. `evaluate` measures a classifier Model Version on a labelled dataset, on our
side, before `model-hub assign`:

```bash
uv run inference-server evaluate --dataset eval/classifier-sample.jsonl \
  --model-dir ../hub/data/models/bart-large-mnli/v2 \
  --baseline-dir ../hub/data/models/bart-large-mnli/v1   # optional: must not be worse
  # --min-accuracy 0.9                                    # optional: lowest accepted accuracy
```

```
dataset eval/classifier-sample.jsonl: 40 examples, labels complaint, finance, praise, sports, technology

bart-large-mnli v2: accuracy 0.95 (38/40)
  complaint   0.88  (7/8)
  finance     0.88  (7/8)
  ...
  line 6: expected finance, got praise
  line 24: expected complaint, got technology

baseline bart-large-mnli v1: accuracy 0.95 (38/40)
  ...

PASSED: bart-large-mnli v2 can be assigned
```

- **Dataset:** a JSONL file with one `{"text": "...", "label": "..."}` per line. Every label in the
  file is a candidate label for every text, as a caller of `/v1/model/classifier` names them. A
  text counts as correct when its best label is the expected one.
  [`eval/classifier-sample.jsonl`](eval/classifier-sample.jsonl) holds 40 made-up English texts,
  8 for each of the demo's labels. For a real customer, use a few hundred of their texts,
  labelled by people.
- **Result:** exit code `0` when the version passes, `6` when it has fewer correct answers than
  the baseline or is below `--min-accuracy`, `1` for an unusable dataset or Model Version folder.
  So a script can run `evaluate && model-hub assign …`.
- **Classifiers only:** a language model is refused before its weights are loaded, because it has
  no single right answer per text.
- **No texts in the output:** misses are named by line number and label.
- **Needs no settings** (no API Key, no Model Hub): it reads the two folders and the dataset.
  `model-hub assign` itself doesn't check anything; whoever assigns runs `evaluate` first.

## API

Full description: [docs/openapi.json](docs/openapi.json) (regenerate with
`uv run inference-server openapi > docs/openapi.json`; a test checks it's current).
Interactive docs at `/docs` with `INFERENCE_API_DOCS=true`.

| Method | Path | Auth | Returns |
|---|---|---|---|
| GET | `/health` | none | `{"status": "ok"}` while the process runs |
| GET | `/ready` | none | 200 when the model is loaded, 503 while `loading`; also names the loaded Model Version and its `task` (open for Docker and monitoring, not secret) |
| GET | `/v1/model` | API Key | the loaded Model Version (from its Manifest), its status and `task` (`classify` or `generate`) |
| POST | `/v1/model/classifier` | API Key | for each text, every label with a score, best first (classification model) |
| POST | `/v1/model/generative` | API Key | the assistant's next message in a chat (language model) |

**Which endpoint works** depends on the Model Version, read from the architecture in its
`config.json`: `…ForSequenceClassification` → `/v1/model/classifier`, `…ForCausalLM` → `/v1/model/generative`. The
other endpoint answers `409` naming the right one. Any other architecture fails to load
([ADR 0007](../docs/adr/0007-language-model-as-model-version.md)).

`/v1/model/classifier` request:

```json
{"texts": ["The delivery was late."], "labels": ["complaint", "shipping", "praise"], "multi_label": true}
```

- **Zero-shot:** the caller names the labels; the model (an NLI model such as
  `bart-large-mnli`) scores how well each label fits each text.
- `multi_label: false` (default): the scores of one text add up to 1, exactly one label fits.
  `true`: each label is scored on its own, several can fit.

`/v1/model/generative` request and answer:

```json
{"messages": [{"role": "system", "content": "You are a concise assistant."},
              {"role": "user", "content": "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."}],
 "max_new_tokens": 64, "temperature": 0}

{"model": "qwen2.5-0.5b-instruct", "version": "v1",
 "text": "Please pay our invoice #4411 by the end of the next business day.",
 "finish_reason": "stop", "usage": {"prompt_tokens": 43, "completion_tokens": 19}}
```

- **Roles:** `system`, `user`, `assistant`; the model's own chat template builds the prompt.
- `temperature: 0` (default): always the most likely answer, so the same request gives the same
  answer. Higher (up to 2): more varied, using the model's `top_p`/`top_k`.
- `finish_reason`: `stop` when the model ended its answer, `length` when cut off at
  `max_new_tokens` (default and maximum `INFERENCE_MAX_NEW_TOKENS`).
- **Speed:** CPU only, one request at a time. Qwen2.5-0.5B in Docker on a MacBook: about 4–5
  tokens/s (4–5 s for a 20-token answer). The whole answer comes at once; there's no streaming.

Status codes: `401` API Key missing or wrong · `409` endpoint doesn't fit the loaded Model Version ·
`422` request outside the limits (empty, too many texts, labels or messages, too long, duplicate
labels, `max_new_tokens` or `temperature` out of range, or a chat that doesn't fit the model's context) · `503` model not loaded yet, or busy with
other requests for longer than `INFERENCE_BUSY_TIMEOUT_SECONDS` (then with `Retry-After`: retry
after that many seconds).

## Settings

Environment variables, or a `.env` file ([.env.example](.env.example)). The file is read from the
current directory; use `inference-server serve --env-file PATH` to read another one. Environment
variables win over the file. If a setting is missing, the error says which file was looked for.

A relative `INFERENCE_MODEL_DIR` **in the `.env` file** counts from the folder of that file, so
`inference-server serve --env-file inference/.env` works from any directory. A relative path from
an environment variable or `--model-dir` counts from the current directory, as usual on the
command line.

Each service keeps its own `.env`: the Model Hub runs on our side and the Inference Server on the
customer's server, so their secrets must never share a file.

| Variable | Default | Meaning |
|---|---|---|
| `INFERENCE_API_KEY` | **required** | the API Key callers send as `Authorization: Bearer <key>`, at least 32 characters; the server won't start without it |
| `INFERENCE_MODEL_DIR` | `./models/current`, or `<MODELS_DIR>/<name>/<version>` when name and version are set | folder of one Model Version (`manifest.json` + files); relative paths in `.env` count from the file's folder |
| `INFERENCE_MODELS_DIR` | `./models` (`/models` in the image) | parent folder of downloaded Model Versions |
| `INFERENCE_MODEL_NAME`, `INFERENCE_MODEL_VERSION` | none | the Model Version to serve and, with `fetch` / `serve --fetch`, to download. Without a version (empty counts as unset), the server follows the Assigned Version from the Model Hub |
| `INFERENCE_UPDATE_INTERVAL_SECONDS` | `300` | how often to ask the Model Hub for the Assigned Version (when following it), at least 1 |
| `INFERENCE_DELETE_OLD_VERSIONS` | `true` | after a switch, delete this model's Model Versions other than the new and the replaced one. Set `false` if servers sharing the volume pin other versions |
| `INFERENCE_HUB_URL` | none | the Model Hub, e.g. `https://models.example.com`; must be https |
| `INFERENCE_HUB_TOKEN` or `INFERENCE_HUB_TOKEN_FILE` | none | the Customer Token, directly or from a file (Docker secret); never logged |
| `INFERENCE_HUB_ALLOW_HTTP` | `false` | allow a plain-http Model Hub (local development only) |
| `INFERENCE_MAX_TEXTS` | `16` | texts per request |
| `INFERENCE_MAX_TEXT_CHARS` | `2000` | characters per text |
| `INFERENCE_MAX_LABELS` | `10` | labels per request |
| `INFERENCE_MAX_LABEL_CHARS` | `100` | characters per label |
| `INFERENCE_MAX_MESSAGES` | `16` | messages per `/v1/model/generative` request |
| `INFERENCE_MAX_MESSAGE_CHARS` | `4000` | characters per message |
| `INFERENCE_MAX_NEW_TOKENS` | `256` | longest answer in tokens (default of `max_new_tokens`, and its maximum; at most 4096) |
| `INFERENCE_BUSY_TIMEOUT_SECONDS` | `30` | how long a request waits while the model is busy, then `503` with `Retry-After` (half this, rounded up). Requests aren't served in arrival order, so under load some get `503` and retry. A waiting request holds a worker thread for at most this long; status checks and authentication don't need one |
| `INFERENCE_API_DOCS` | `false` | serve `/docs`, `/redoc`, `/openapi.json` |
| `INFERENCE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`, also for uvicorn's lines |

**Docker Compose variables.** `docker compose` run in this folder reads the same `.env` for its
`${VAR}` substitution, so one file serves the server and `compose.yaml`. The `INFERENCE_*` settings
above reach the container through it; these are used by compose itself (all in
[.env.example](.env.example)):

| Variable | Default | Meaning |
|---|---|---|
| `INFERENCE_PORT` | `8000` | port on 127.0.0.1 |
| `INFERENCE_START_PERIOD` | `30m` | how long the healthcheck allows the first start (model download) |
| `INFERENCE_HUB_TOKEN_FILE` | `./secrets/hub_token` | file with the Customer Token, mounted as a Docker secret (compose reads it as a path; the server reads the mounted secret) |
| `HUB_PORT`, `HUB_DATA_DIR`, `HUB_UID`, `HUB_GID` | `8080`, `../hub/data`, `10001`, `10001` | only for `--profile local-hub` (a local Model Hub): its port, the data folder it serves read-only, and the user it runs as; on Linux use your own ids so it can read the `0600` tokens file |

## Logs

One line per event on stdout, in the same format for the server's own lines and uvicorn's:

```text
2026-12-02T12:24:53.977Z INFO inference_server request_id=case-1 classified model=bart-large-mnli version=v1 texts=1 labels=3 multi_label=False ms=231
2026-12-02T12:24:53.978Z INFO uvicorn.access request_id=case-1 10.0.0.7:52213 - "POST /v1/model/classifier HTTP/1.1" 200
```

- **Timestamps** are UTC. **Level:** `INFERENCE_LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR`).
- **Request id:** every response carries `X-Request-ID`. A caller can send its own (letters,
  digits, `.`, `_`, `-`, up to 64 characters), otherwise the server makes one. It's on every line
  logged for that request, so a customer's report can be matched to the logs.
- **Never in the logs:** request texts and labels, the API Key, the Customer Token. The access
  log drops query strings.

## Security properties

- **Network:** only the download step and the updater's question for the Assigned Version go
  online, and only to `INFERENCE_HUB_URL`: no redirects
  are followed (they could lead to another domain), https is required, the Customer Token is never
  logged. Serving is offline: Hugging Face libraries are switched offline (`HF_HUB_OFFLINE=1`) and
  the model is loaded with `local_files_only=True`. Every test runs with network connections
  blocked; the Model Hub is mocked
  ([ADR 0004](../docs/adr/0004-download-in-container-only-from-model-hub.md)).
- **Checked downloads:** the Manifest passes the same rules as at startup before any file is
  fetched; every file's sha256 must match before the Model Version is put in place.
- **No code from models:** weights load only from `safetensors` (`use_safetensors=True`), and code
  shipped with a model is never run (`trust_remote_code=False`).
- **Only complete Model Versions:** startup stops with a clear error if `manifest.json` is missing
  or invalid, lists a file type outside the Model Hub's allowlist (`.safetensors`, `.json`, `.txt`,
  `.model`, `.md`) or an unsafe path, a listed file is missing or has the wrong size, or there are
  no safetensors weights. sha256 checksums are checked once when the model is downloaded,
  not on every start ([ADR 0003](../docs/adr/0003-size-check-at-startup-checksums-at-download.md)).
- **API Key:** required (at least 32 characters), compared in constant time, never logged or printed.
- **Customer data:** texts, chat messages and generated answers are never logged, only counts
  and timings.
- **Limits:** request size limits protect memory and CPU.

## Development

```bash
uv run pytest                 # tests; fails below 100% coverage
uv run ruff check . && uv run ruff format --check .
```

The Manifest rules are copied from the Model Hub; `tests/test_hub_rules.py` fails if they drift
apart. The tests build a tiny random BART model (about 50 KB) on the fly, so the real loading and
classification code runs without downloading anything. CI: `.github/workflows/inference-ci.yml`.

## Known limits and next steps

- **Twice the memory during a switch:** the old Model Version answers until the new one is
  loaded. A server that can't hold both needs a short downtime instead (stop, then load), which
  isn't built.
- **Several servers on one volume** download a new version once (lock file), but each loads it on
  its own; with `INFERENCE_DELETE_OLD_VERSIONS=true` one of them may delete a version another one
  pinned.
- **CPU only:** `torch` comes from the CPU-only index to keep the image small. A GPU variant
  would be a separate image.
- **One request at a time** per model: torch already uses all CPU cores for one request.
  For more throughput, run several containers (see Stage 4 notes on sharing one server).
- **One API Key for all applications:** every application of the customer sends the same
  `INFERENCE_API_KEY`, so a leak exposes all of them and one application can't be locked out
  alone. Next step: named API Keys per application, stored hashed (e.g. in SQLite on the volume),
  revocable one by one, with the application named in the log. Until then: one Inference Server
  (or one key) per application.
- **No rate limits:** nothing limits requests per API Key or failed attempts per client IP.
  Worth adding: `429` with `Retry-After`, never blocking a valid key.
