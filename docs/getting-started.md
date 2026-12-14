# Getting started in depth

The [README](../README.md) covers the overview, prerequisites and the one-command quick start. This page goes further: every step by hand, how it would run at a customer, other models, the interfaces and common problems.

## Contents

1. [Step by step: try everything locally](#1-step-by-step-try-everything-locally)
2. [Concept: how it would run at the customer](#2-concept-how-it-would-run-at-the-customer)
3. [Using a different model](#3-using-a-different-model)
4. [Usage: the interfaces](#4-usage-the-interfaces)
5. [Common problems](#5-common-problems)

## 1. Step by step: try everything locally

At the end, the Model Hub and Inference Server run on your machine. You classify a text, roll out an update without downtime and go back to the old version. All commands start in the repository's root folder.

### Step 1: get the repository

```bash
git clone https://github.com/farzamtm/onprem-model-delivery.git
cd onprem-model-delivery
```

### Step 2: download a model

We use `facebook/bart-large-mnli` (1.6 GB), a model for text classification. Only the safe files (safetensors, configuration, tokenizer) are downloaded, at a fixed revision:

```bash
uvx --from huggingface_hub hf download facebook/bart-large-mnli \
  --revision d7645e127eaf1aefc7862fd59a17a5aa8558b8ce --local-dir /tmp/bart-large-mnli \
  config.json merges.txt model.safetensors tokenizer.json tokenizer_config.json vocab.json
```

### Step 3: publish the model in the Model Hub

```bash
cd hub
uv sync
export MODEL_HUB_STORAGE_DIR=$PWD/data/models MODEL_HUB_TOKENS_FILE=$PWD/data/tokens/tokens.json
export MODEL_HUB_ASSIGNMENTS_FILE=$PWD/data/tokens/assignments.json

uv run model-hub publish /tmp/bart-large-mnli --model bart-large-mnli --version v1
```

This creates the Model Version `bart-large-mnli` `v1` in `hub/data/models/`, with a Manifest that contains the size and sha256 of every file. A published version can't be overwritten; a fix becomes a new version.

### Step 4: create a Customer Token

The Inference Server needs a key to download from the Model Hub. The key is shown **only once**; we write it directly into the file that Docker passes to the container as a secret:

```bash
mkdir -p ../inference/secrets
uv run model-hub token add --customer acme --models '*' 2>/dev/null | tail -1 > ../inference/secrets/hub_token
```

`--models '*'` allows all models, so that you can also load the language model in step 9. For a real customer you name only their models, e.g. `--models bart-large-mnli`. The Model Hub stores only a hash of the key; `inference/secrets/` is not in git.

### Step 5: assign a version to the customer

The Inference Server asks the Model Hub which version it should use. Without an assignment it doesn't start.

```bash
uv run model-hub assign --customer acme --model bart-large-mnli --version v1
cd ..
```

### Step 6: start the Model Hub and Inference Server

Both run as Docker containers. The `local-hub` profile also starts the Model Hub from `hub/`; at the customer only the Inference Server runs. (Steps 2 to 6 in one command, Docker only: `docker compose up -d` in the root folder, see the [quick start](../README.md#3-quick-start-one-command).)

```bash
cd inference
export HUB_UID=$(id -u) HUB_GID=$(id -g)       # the Model Hub reads the token file as your user
export INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export INFERENCE_HUB_URL=http://model-hub:8080 INFERENCE_HUB_ALLOW_HTTP=true   # local only: http instead of https
export INFERENCE_UPDATE_INTERVAL_SECONDS=10    # for trying it out, ask for updates every 10 s (default: 300)

docker compose --profile local-hub up -d --build
docker compose logs -f inference               # stop with Ctrl+C as soon as "model ready" appears
```

On first start the server downloads the model from the Model Hub (locally 10 to 40 seconds in our runs), checks every checksum and loads it into memory. The log then shows, for example:

```text
… downloading model=bart-large-mnli/v1 files=6 bytes=1632149330 from http://model-hub:8080
… model=bart-large-mnli/v1 downloaded, every sha256 matches, seconds=4.2
… model ready model=bart-large-mnli/v1 seconds=0.8
```

Check whether it is ready:

```bash
curl http://127.0.0.1:8000/ready
# {"status":"ready","model":"bart-large-mnli","version":"v1",…}
```

You need `INFERENCE_API_KEY` in the next steps. Stay in the same terminal, or show the value with `echo $INFERENCE_API_KEY`.

### Step 7: classify a text

You provide texts and the possible categories (labels); the model scores how well each category fits:

```bash
curl -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."],
       "labels": ["technology", "finance", "sports"]}' \
  http://127.0.0.1:8000/v1/model/classifier
```

Response (shortened): the categories by probability, and which Model Version answered:

```json
{"model": "bart-large-mnli", "version": "v1",
 "results": [{"labels": [{"label": "finance", "score": 0.91},
                         {"label": "technology", "score": 0.07},
                         {"label": "sports", "score": 0.02}]}]}
```

### Step 8: roll out an update without downtime and go back

Publish a new version and assign it to the customer. For trying it out, the same files as `v2` are enough:

```bash
cd ../hub
uv run model-hub publish /tmp/bart-large-mnli --model bart-large-mnli --version v2
uv run model-hub assign --customer acme --model bart-large-mnli --version v2
cd ../inference
docker compose logs -f inference
```

Within about 10 seconds the server notices the new assignment. It downloads `v2` next to `v1`, loads it into memory and switches. Until then `v1` keeps answering all requests:

```text
… Assigned Version changed model=bart-large-mnli from=v1 to=v2, updating in the background
… model=bart-large-mnli/v2 downloaded, every sha256 matches, seconds=3.9
… switched model=bart-large-mnli from=v1 to=v2 seconds=4.3
```

`curl http://127.0.0.1:8000/ready` now shows `"version":"v2"`. **Back to the old version:** simply assign `v1` again. It is still on the volume, so it is only loaded, not downloaded:

```bash
(cd ../hub && uv run model-hub assign --customer acme --model bart-large-mnli --version v1)
```

### Step 9 (optional): a language model

Instead of classifying, the Inference Server can also write chat answers. Download `Qwen/Qwen2.5-0.5B-Instruct` (around 1 GB), publish it and assign it:

```bash
uvx --from huggingface_hub hf download Qwen/Qwen2.5-0.5B-Instruct \
  --revision 7ae557604adf67be50417f59c2c2f167def9a775 --local-dir /tmp/qwen2.5-0.5b-instruct \
  config.json generation_config.json merges.txt model.safetensors tokenizer.json \
  tokenizer_config.json vocab.json README.md

cd ../hub
uv run model-hub publish /tmp/qwen2.5-0.5b-instruct --model qwen2.5-0.5b-instruct --version v1
uv run model-hub assign --customer acme --model qwen2.5-0.5b-instruct --version v1
cd ../inference
INFERENCE_MODEL_NAME=qwen2.5-0.5b-instruct docker compose --profile local-hub up -d
```

As soon as `/ready` reports 200:

```bash
curl -H "Authorization: Bearer $INFERENCE_API_KEY" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."}],
       "max_new_tokens": 64}' \
  http://127.0.0.1:8000/v1/model/generative
```

The answer takes a few seconds on the CPU. The server tells from the model itself which endpoint works: a language model answers `/v1/model/generative`, a classifier `/v1/model/classifier`; the other one answers with `409`. Back to the classifier: run the same command without `INFERENCE_MODEL_NAME=…`.

### Step 10: clean up

```bash
docker compose --profile local-hub down -v     # remove the containers and the model volume
(cd ../hub && uv run model-hub token list)     # list keys (without the secret)
(cd ../hub && uv run model-hub token revoke <id>)
```

The published versions stay in `hub/data/models/`. If you don't need them any more, delete the `hub/data/` folder by hand.

## 2. Concept: how it would run at the customer

> **Not in operation.** There is no production Model Hub and no customer server. This section describes how the solution would be deployed in the scenario. Only the local flow from sections 3 and 4 has been tried and measured; the Docker images are built into the GitHub Container Registry with every release, but run nowhere.

### What we would do

1. **Run the Model Hub**, with HTTPS on our subdomain (e.g. `models.example.com`). The image is published with every release: `ghcr.io/farzamtm/model-hub:<version>`. Settings and volumes: [hub/README.md](../hub/README.md#operating). (Running it on Azure is planned; see [How it fits the stack](overview.md#how-it-fits-the-stack-fastapi-hugging-face-docker-azure) in the overview.)
2. **Publish the model:** `model-hub publish <folder> --model <name> --version <version>`
3. **Create a Customer Token**, only for this customer's models: `model-hub token add --customer <customer> --models <name>`. Hand the key over to the customer securely.
4. **Assign a version:** `model-hub assign --customer <customer> --model <name> --version <version>`

### What would run on the customer's server

Only the Inference Server would run there, as the image `ghcr.io/farzamtm/inference-server:<version>`; the template is [inference/compose.yaml](../inference/compose.yaml). Instead of `build: .` you enter the published image there.

```bash
cd inference
mkdir -p secrets && printf '%s' "<Customer Token>" > secrets/hub_token
export INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
INFERENCE_HUB_URL=https://models.example.com docker compose up -d
```

- **First start:** takes as long as the download, e.g. 12 GB over 50 Mbit/s about 32 minutes. `INFERENCE_START_PERIOD` (default `30m`) must cover this time, otherwise Docker reports the container as *unhealthy*. Rule of thumb: model size ÷ line speed, plus a margin.
- **Restarts** download nothing; the model is on the volume.
- **Updates:** we assign a new version (`model-hub assign`). The server asks every 5 minutes and switches without downtime. **Rollback:** assign the old version again.
- **Memory:** when switching, two models are loaded for a short time. The container's memory limit must be **twice the size of the model**.
- **Fixed version instead of automatic updates:** set `INFERENCE_MODEL_VERSION=v1`. Then the server never asks, and a change needs a restart.
- **New software** (a new image) means a short restart of a few seconds; the model is not downloaded again.
- **All settings** are in [inference/README.md](../inference/README.md#settings).

### What is still missing

For real operation, three things are missing above all (details and reasoning: [Limits and next steps](overview.md#limits-and-next-steps) in the overview):

- **One API Key per application:** Today all of a customer's applications share one API Key (`INFERENCE_API_KEY`). A leak affects all of them, and a single application can't be blocked. Customer Tokens are already per customer.
- **Rate limits:** Neither the Model Hub nor the Inference Server limits the number of requests. Limits per Customer Token or API Key and for failed logins (`429` with `Retry-After`) would make sense, without ever locking out a valid key.
- **SQLite instead of JSON files:** Customer Tokens and assignments are stored in JSON files with their own lock file. A SQLite file would be the next step; a shared database such as PostgreSQL only with several instances of the Model Hub.

## 3. Using a different model

There are three cases, from smallest to largest.

### Case 1: switch between the two prepared models in the demo

```bash
./demo.sh llm          # language model Qwen2.5-0.5B-Instruct  → /v1/model/generative
./demo.sh classifier   # classifier bart-large-mnli            → /v1/model/classifier
```

The Inference Server restarts with the other model; the first time it is downloaded. After that, `./demo.sh chat` talks to this model (see the [quick start](../README.md#3-quick-start-one-command)).

### Case 2: same model name, new version (the normal update, without downtime)

For example an improved model of the same kind, or one retrained on your own data.

```bash
cd hub
uv run model-hub publish /path/to/new/model/folder --model qwen2.5-0.5b-instruct --version v2
uv run model-hub assign --customer acme --model qwen2.5-0.5b-instruct --version v2
```

- **Switching:** The Inference Server notices the new assignment at its next check (every 5 minutes by default), downloads v2 in the background and switches while v1 keeps answering. `./demo.sh update` does exactly that.
- **Rollback:** assign v1 again; v1 is still on the volume and is only loaded.
- **Same kind:** If the new version is a different kind of model (language model instead of classifier), the server doesn't switch, because the applications would call a different endpoint. That is case 3.

### Case 3: a different model, e.g. a larger language model or a different classifier

**What the model must meet:**

- **A folder from `save_pretrained()`** from Hugging Face (`config.json`, weights, tokenizer).
- **Weights as `safetensors`.** `model-hub publish` rejects pickle files (`.bin`, `.pt`, …), because they can run code when loaded. Only `.safetensors`, `.json`, `.txt`, `.model` and `.md` are allowed.
- **An architecture built into `transformers`.** The `config.json` must name an architecture ending in **`…ForCausalLM`** (language model, `/v1/model/generative`) or **`…ForSequenceClassification`** (classifier, `/v1/model/classifier`). The server never runs code shipped with a model; models that need `trust_remote_code` therefore don't work.
- **A language model needs a chat template and an end token** (usual for instruct models), otherwise it doesn't load.

**Steps:**

```bash
cd hub
uv run model-hub publish /path/to/model --model my-model --version v1          # 1. publish
uv run model-hub token add --customer acme --models my-model                     # 2. Customer Token that covers the model
uv run model-hub assign --customer acme --model my-model --version v1            # 3. assign
cd ../inference
INFERENCE_MODEL_NAME=my-model docker compose up -d                               # 4. restart the server with the model
```

- **Why a restart:** Unlike case 2, this is a deliberate change. The applications may call a different endpoint afterwards ([ADR 0007](adr/0007-language-model-as-model-version.md)).
- **Memory and speed:** Larger models need more memory, briefly twice as much when switching to a new version, and usually a GPU for usable speed. The Inference Server currently runs on the CPU only.
- **Adding it to the demo:** In `demo.sh`, add an entry to the `model_info` table (Hugging Face repository, fixed revision, size, task, file list) and a command to switch to it.

## 4. Usage: the interfaces

### Inference Server (at the customer, port 8000)

All calls except `/health` and `/ready` need the header `Authorization: Bearer <API Key>`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | is the process running? |
| GET | `/ready` | is the model loaded? `200` yes, `503` not yet; names the model, version and task |
| GET | `/v1/model` | which Model Version is loaded, with files and size |
| POST | `/v1/model/classifier` | classify texts (classifier), see step 7 |
| POST | `/v1/model/generative` | write a chat answer (language model), see step 9 |

Responses with an error code: `401` API Key missing or wrong · `409` wrong endpoint for this model · `422` request outside the limits (e.g. too many or too long texts) · `503` model not loaded yet or currently busy (with `Retry-After`: try again that many seconds later).

In detail, with all fields: [inference/README.md](../inference/README.md#api) and [inference/docs/openapi.json](../inference/docs/openapi.json).

### Model Hub (at our side, port 8080)

All calls except `/health` need the header `Authorization: Bearer <Customer Token>`. Normally only the Inference Server calls this interface.

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/models` | models this key may download |
| GET | `/v1/models/{model}/versions` | published versions |
| GET | `/v1/models/{model}/assigned` | the version this customer should use |
| GET | `/v1/models/{model}/{version}/manifest` | files with size and sha256 |
| GET | `/v1/models/{model}/{version}/files/{path}` | one file; interrupted downloads can be resumed |

In detail: [hub/README.md](../hub/README.md#api).

### Commands for us (`model-hub`, in the `hub/` folder)

| Command | What it does |
|---|---|
| `uv run model-hub publish <folder> --model M --version V` | publish a model folder as a new Model Version |
| `uv run model-hub token add --customer C --models M` | create a Customer Token (shown once) |
| `uv run model-hub token list` | list keys, without the secret |
| `uv run model-hub token revoke <id>` | revoke a key immediately |
| `uv run model-hub assign --customer C --model M --version V` | assign a version (update or rollback) |
| `uv run model-hub unassign --customer C --model M` | remove an assignment |
| `uv run model-hub assignments list` | show all assignments |

The commands read `MODEL_HUB_STORAGE_DIR`, `MODEL_HUB_TOKENS_FILE` and `MODEL_HUB_ASSIGNMENTS_FILE` (see step 3).

## 5. Common problems

| What you see | Cause | Fix |
|---|---|---|
| Inference Server exits with exit code 5: "assign one … or set INFERENCE_MODEL_VERSION" | no version is assigned to the customer | `model-hub assign …` (step 5); Docker restarts the container by itself |
| Exit code 5 with `401` from the Model Hub | Customer Token wrong or revoked | create a new key and write it to `inference/secrets/hub_token` |
| Model Hub doesn't start: can't read the token file | the container doesn't run as the owner of `hub/data` | `export HUB_UID=$(id -u) HUB_GID=$(id -g)` before `docker compose up` |
| Inference Server doesn't start: `INFERENCE_API_KEY` missing | API Key not set or too short | at least 32 characters, see step 6 |
| Container is *unhealthy* while it is still downloading | the start period isn't long enough for the download | increase `INFERENCE_START_PERIOD` ([section 2](#2-concept-how-it-would-run-at-the-customer)) |
| `port is already allocated` (manual steps) | port 8080 or 8000 taken | e.g. set `HUB_PORT=8081 INFERENCE_PORT=8001`; `./demo.sh up` finds a free port by itself |
| `./demo.sh`: `Port … is taken` | a fixed `HUB_PORT` or `INFERENCE_PORT` is taken | set a different port or leave out the variable |
| `curl` returns `401` | API Key missing or wrong | header `Authorization: Bearer $INFERENCE_API_KEY` |
| `curl` returns `409` | endpoint doesn't match the model | classifier: `/v1/model/classifier`; language model: `/v1/model/generative` |
| `curl` returns `503` | model is still loading or busy | wait for `/ready`, or try again after `Retry-After` seconds |
| Update doesn't arrive | the server asks only every `INFERENCE_UPDATE_INTERVAL_SECONDS` | wait (default 5 minutes) and look at `docker compose logs inference` |

The exit codes mean: `1` wrong settings · `3` model couldn't be loaded · `4` download failed, a retry is worthwhile · `5` download failed, a human has to change something. More on this: [inference/README.md](../inference/README.md#docker).
