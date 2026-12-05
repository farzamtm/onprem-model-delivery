# Model Hub (Stage 1)

A private, token-protected service that serves versioned ML models from **one domain**.
On-prem servers download models from here instead of receiving them inside the Docker image.
What was built and why, with proof: [docs/task1-model-hub.md](../docs/task1-model-hub.md).
How it fits together, trade-offs and next steps (German, Stage 4): [docs/task4-presentation.md](../docs/task4-presentation.md), slides in [slides/](../slides/).

```
on-prem server ──HTTPS + Bearer token──► Model Hub (this service)
                                            │ checks the Customer Token
                                            │ streams files itself (never redirects)
                                            ▼
                                         storage: <model>/<version>/manifest.json + files
```

## Quick start (local)

Requirements: [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cd hub
uv sync

# 1. Get a model folder (only safetensors + config/tokenizer, pinned revision)
uvx --from huggingface_hub hf download facebook/bart-large-mnli \
  --revision d7645e127eaf1aefc7862fd59a17a5aa8558b8ce --local-dir /tmp/bart-large-mnli \
  config.json merges.txt model.safetensors tokenizer.json tokenizer_config.json vocab.json

# Or a language model for /v1/model/generative (Stage 3.5): Qwen2.5-0.5B-Instruct, Apache-2.0, ~1 GB
uvx --from huggingface_hub hf download Qwen/Qwen2.5-0.5B-Instruct \
  --revision 7ae557604adf67be50417f59c2c2f167def9a775 --local-dir /tmp/qwen2.5-0.5b-instruct \
  config.json generation_config.json merges.txt model.safetensors tokenizer.json \
  tokenizer_config.json vocab.json README.md
# then: uv run model-hub publish /tmp/qwen2.5-0.5b-instruct --model qwen2.5-0.5b-instruct --version v1

# 2. Publish it as a Model Version
export MODEL_HUB_STORAGE_DIR=$PWD/data/models MODEL_HUB_TOKENS_FILE=$PWD/data/tokens/tokens.json
export MODEL_HUB_ASSIGNMENTS_FILE=$PWD/data/tokens/assignments.json
uv run model-hub publish /tmp/bart-large-mnli --model bart-large-mnli --version v1

# 3. Create a Customer Token (printed once; store it safely)
uv run model-hub token add --customer acme --models bart-large-mnli

# 4. Run the hub as your own user, so it can read the private token file
export HUB_UID=$(id -u) HUB_GID=$(id -g)
docker compose up -d --build        # http://127.0.0.1:8080, set HUB_PORT to change
```

## Downloading a model

```bash
H=http://127.0.0.1:8080; T=<token>
curl -H "Authorization: Bearer $T" $H/v1/models
curl -H "Authorization: Bearer $T" $H/v1/models/bart-large-mnli/versions
curl -H "Authorization: Bearer $T" $H/v1/models/bart-large-mnli/v1/manifest

# Download a file; -C - resumes an interrupted download
curl -H "Authorization: Bearer $T" -C - -o model.safetensors \
  $H/v1/models/bart-large-mnli/v1/files/model.safetensors
shasum -a 256 model.safetensors     # compare with the sha256 in the manifest
```

## API

Interactive docs: `http://127.0.0.1:8080/docs` (or `/redoc`) when running with compose. Full description in the repo: [docs/openapi.json](docs/openapi.json) (regenerate with `uv run model-hub openapi > docs/openapi.json`; a test checks it's current).

| Method | Path | Auth | Returns |
|---|---|---|---|
| GET | `/health` | none | `{"status": "ok"}` |
| GET | `/v1/models` | token | models this token may use |
| GET | `/v1/models/{model}/versions` | token | published versions |
| GET | `/v1/models/{model}/assigned` | token | the Assigned Version for the token's customer: `{"model", "version", "assigned_at"}`, `version` and `assigned_at` null if none |
| GET | `/v1/models/{model}/{version}/manifest` | token | files with size and sha256 |
| GET, HEAD | `/v1/models/{model}/{version}/files/{path}` | token | the file; supports `Range` |

Status codes: `401` missing, unknown or revoked token · `403` model outside the token's scope
(also for unknown models, so model names don't leak) · `404` unknown version or file ·
`404` also for an invalid model name, and on `…/assigned` for a model with no published Model Version · `206` partial content · `416` range past the end of the file.

## Operating

The Docker image (`ghcr.io/<owner>/model-hub:<version>`, published on every release) holds no
models and no tokens; mount them as in `compose.yaml`. `docker compose up --build` builds the
same image locally from this folder.

| Command | What it does |
|---|---|
| `model-hub publish <dir> --model M --version V` | Publish a folder as a new Model Version. Refuses to overwrite a version. Accepts only `.safetensors`, `.json`, `.txt`, `.model`, `.md` files, so pickle weights (`.bin`, `.pt`, `.joblib`, …) and unknown types are refused. |
| `model-hub token add --customer C --models a,b` | Create a token for some models (`*` = all). The plain token is printed once. |
| `model-hub token list` | List tokens (never shows secrets). |
| `model-hub token revoke <id>` | Revoke one token. Takes effect immediately, no restart. |
| `model-hub assign --customer C --model M --version V` | Set the Assigned Version of M for C, replacing the previous one (printed as `was: …`). Refuses a Model Version that isn't published; warns if no active token of C may download M. Checks the tokens file first, so a broken one assigns nothing. |
| `model-hub unassign --customer C --model M` | Remove C's Assigned Version of M. |
| `model-hub assignments list` | List all Assigned Versions as JSON. |
| `model-hub serve --host H --port P` | Run the server (what the Docker image runs). |

Settings: environment variables, or a `.env` file ([.env.example](.env.example)). The file is read
from the current directory; `model-hub --env-file PATH serve` (or any other command) reads another
one, and a missing `--env-file` is an error. Environment variables win over the file, and relative
paths count from the current directory. The file holds no secrets: Customer Tokens live only as
hashes in the tokens file. The Docker image sets its paths as environment variables, so it needs no
`.env`. Each service keeps its own `.env`: the Model Hub runs on our side and the Inference Server
at the customer, so the two never share a file.

| Variable | Default | Meaning |
|---|---|---|
| `MODEL_HUB_STORAGE_BACKEND` | `local` | where models are stored; only `local` so far (Azure Blob planned) |
| `MODEL_HUB_STORAGE_DIR` | `./data/models` (`/data/models` in Docker) | where Model Versions are stored |
| `MODEL_HUB_TOKENS_FILE` | `./data/tokens.json` (`/data/tokens/tokens.json` in Docker) | hashed Customer Tokens |
| `MODEL_HUB_ASSIGNMENTS_FILE` | `./data/assignments.json` (`/data/tokens/assignments.json` in Docker) | Assigned Versions per customer and model |
| `MODEL_HUB_API_DOCS` | `false` (`true` in compose) | serve `/docs`, `/redoc`, `/openapi.json`; keep off on the customer-facing hub |
| `MODEL_HUB_CHUNK_SIZE` | `1048576` | streaming chunk size in bytes |
| `MODEL_HUB_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`, also for uvicorn's lines |

## Assigning Model Versions

Inference Servers ask `GET /v1/models/{model}/assigned` which Model Version their customer should
run, and switch to it when it changes. Set it per customer and model:

```bash
uv run model-hub assign --customer acme --model bart-large-mnli --version v2   # roll forward
uv run model-hub assign --customer acme --model bart-large-mnli --version v1   # roll back
```

The hub re-reads the file on the next request, so no restart is needed. With nothing assigned the
answer is `"version": null`, and the Inference Server keeps the Model Version it has. The file sits
next to the tokens (same folder, same `0600` mode), so Docker needs no extra volume. Each answer
is logged as `assignment customer=… token=… model=… version=…`.

## Logs

One line per event on stdout, in the same format for the hub's own lines and uvicorn's. Downloads
are logged when they start and when they end:

```text
2026-12-02T12:24:53.977Z INFO model_hub request_id=case-1 download customer=acme token=tok_510bd9eb model=demo version=v1 file=model.safetensors bytes=0-29999999/30000000
2026-12-02T12:24:53.992Z INFO model_hub request_id=case-1 download finished customer=acme token=tok_510bd9eb model=demo version=v1 file=model.safetensors bytes_sent=30000000 seconds=0.0
2026-12-02T12:24:55.010Z WARNING model_hub request_id=80669d82… download aborted customer=acme token=tok_510bd9eb model=demo version=v1 file=model.safetensors bytes_sent=6291456 seconds=1.0
```

- **Download outcomes:** `finished`, `aborted` (the client went away) or `failed` (the file
  couldn't be read). Only `finished` means the customer got the whole file.
- **Timestamps** are UTC. **Level:** `MODEL_HUB_LOG_LEVEL`. **Request id:** every response
  carries `X-Request-ID` (the caller's own if it's a safe token, else a new one), and it's on every
  line for that request.
- **Never in the logs:** Customer Tokens (only their id, `tok_…`). The access log drops query
  strings; rejected paths are quoted, so they can't fake `key=value` fields.
- **One writer at a time:** `model-hub token …` and `model-hub assign …` take a lock file next to the data file (`.tokens.json.lock`, `.assignments.json.lock`), so two commands at once can't lose an update.
- **Broken or unreadable tokens or assignments file** (e.g. a bad hand edit, or rewritten with an owner the hub can't read): the running hub keeps what it
  read before and logs one ERROR line until the file is fixed. At startup, and in the CLI, a
  broken file is an error, so the CLI never overwrites it.

## Security properties

- **One domain:** files are streamed by the hub; there are no redirects to other hosts.
- **Tokens:** 256-bit random, stored only as sha256 in a file readable by its owner only, compared in constant time, limited to named models, revocable one by one.
- **Integrity:** every file has a sha256 in the Manifest and in the `X-Checksum-Sha256` / `ETag` headers.
- **No code execution from models:** only an allowlist of file types is accepted, and weights must be `safetensors`.
- **No path tricks:** only files listed in the Manifest can be downloaded; names and paths are validated.
- **Immutable versions:** a published version is never overwritten; publishing is atomic.
- **Container:** non-root user, read-only root filesystem, no capabilities, models and tokens mounted read-only.
  It runs as `HUB_UID:HUB_GID` (the owner of `./data`); if it can't read the token file it refuses to start with a clear error.
- **Audit log:** every download (customer, token id, model, version, file, byte range) and every rejected request is logged.

## Development

```bash
scripts/e2e_task1.sh <model-folder>   # full Stage 1 check in Docker, from an empty data folder
uv run pytest                 # tests; fails below 100% coverage
uv run ruff check . && uv run ruff format --check .
```

CI (`.github/workflows/hub-ci.yml`) runs lint and tests on Python 3.12 and 3.13, `pip-audit` on all
locked dependencies, and a Trivy scan of the Docker image. It runs on pull requests, pushes to
`main` and weekly.

## Known limits and next steps

- **Storage is a local folder.** Azure Blob is the planned next step: implement the `Storage` interface in `src/model_hub/storage.py`, register it in `create_storage`, and select it with `MODEL_HUB_STORAGE_BACKEND`. The API and CLI don't change. Deployment to Azure Container Apps follows.
- **TLS** is expected from the platform in front of the hub (Container Apps or a reverse proxy).
- **Bandwidth:** all downloads pass through the hub. For many customers, put Azure Front Door in front of it on the same domain.
- **Token file** suits a handful of customers and one writer. Next step: one SQLite file for Customer Tokens and Assigned Versions (transactions instead of the lock file in `jsonstore.py`, opened read-only by the hub); a shared database such as PostgreSQL once several hub instances run.
- **No rate limits.** Nothing limits requests per Customer Token, or failed logins per client IP. Worth adding: `429` with `Retry-After`, refusing only failed attempts so a valid token is never locked out (a customer's servers often share one NAT IP). With several instances, use a shared counter or limits at the entrance (Front Door/WAF). See [Stage 4, section 8](../docs/task4-presentation.md#8-wie-wir-die-ergebnisse-künftig-verbessern-können).
