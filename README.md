# On-Prem ML: deliver models over one domain, update without downtime

[![Model Hub CI](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/hub-ci.yml/badge.svg)](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/hub-ci.yml)
[![Inference Server CI](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/inference-ci.yml/badge.svg)](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/inference-ci.yml)
![Coverage](https://img.shields.io/badge/coverage-100%25%20line%20%2B%20branch-brightgreen)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)

An ML model has to run on a customer's own server, and that server's firewall lets through only the Docker registry and **one** of our domains. No Hugging Face, no Blob Storage, no CDN. This project solves that by delivering the model separately from the software: a private **Model Hub** on our domain serves fixed Model Versions, and an **Inference Server** at the customer downloads its Model Version once, checks every file and serves predictions offline.

> **Portfolio project.** There is no production operation and there are no real customers. The customer setup and the cloud hosting are a scenario and a concept; everything here runs and is tested locally.

**Key properties**

- **One domain:** every byte the customer downloads comes from the Model Hub's own domain. It streams files itself and never redirects to storage on another host.
- **Checksummed downloads:** every file in a Model Version's Manifest has a sha256 checksum, checked on download. Models are served only as `safetensors`, so loading a model can't run code.
- **Image without model:** the Docker image holds only the software. The Inference Server downloads its Model Version on first start and keeps it on a volume; a restart needs no network.
- **Zero-downtime switch:** the Model Hub assigns a Model Version per customer. The Inference Server notices, downloads the new version in the background and switches without dropping a request; a language model ships the same way.
- **Tested:** both services are held at 100 % line and branch coverage, with end-to-end checks against real models in Docker.

**Stack:** Python 3.12, FastAPI, Hugging Face Transformers (safetensors only), Docker Compose, uv, GitHub Actions (ruff, pytest, pip-audit, Trivy, label-driven releases with images on GHCR).

**Design decisions** are recorded as ADRs in [docs/adr/](docs/adr/), for example why the Model Hub streams files itself instead of redirecting to Blob Storage ([0001](docs/adr/0001-own-model-hub-on-subdomain.md)), why checksums are checked on download but only sizes at startup ([0003](docs/adr/0003-size-check-at-startup-checksums-at-download.md)), and how the Inference Server switches Model Versions in-process ([0006](docs/adr/0006-inference-server-switches-model-versions-in-process.md)).

**Where to read on**

- **The full write-up** (problem, options, trade-offs, next steps): [docs/overview.md](docs/overview.md); the slide deck is in [slides/](slides/)
- **This file:** how you start and use the project, step by step

## Contents

1. [Overview: architecture and flows](#1-overview)
2. [Prerequisites](#2-prerequisites)
3. [Quick start: one command](#3-quick-start-one-command)
4. [Step by step: try everything locally](#4-step-by-step-try-everything-locally)
5. [Concept: how it would run at the customer](#5-concept-how-it-would-run-at-the-customer)
6. [Using a different model](#6-using-a-different-model)
7. [Usage: the interfaces](#7-usage-the-interfaces)
8. [Common problems](#8-common-problems)
9. [Development and tests](#9-development-and-tests)
10. [Project structure and documentation](#10-project-structure-and-documentation)

## 1. Overview

The project consists of two services:

| Service | Folder | Runs at | Purpose |
|---|---|---|---|
| **Model Hub** | [`hub/`](hub/) | us, on our domain | provides models in fixed versions, only with a key (Customer Token) |
| **Inference Server** | [`inference/`](inference/) | the customer, as a Docker container | downloads the model from the Model Hub, answers requests from the customer's applications |

### Architecture

```mermaid
flowchart LR
    subgraph uns["Our side: one domain, e.g. models.example.com"]
        team(["ML team"])
        cli["model-hub CLI<br/>publish · token add · assign"]
        hub["Model Hub<br/>FastAPI"]
        models[("Model Versions<br/>with Manifest (sha256)")]
        keys[("Customer Tokens (hash only)<br/>Assigned Versions")]
    end
    subgraph kunde["Customer's server"]
        inf["Inference Server<br/>Docker, image without model"]
        vol[("Volume /models<br/>Model Versions")]
        apps(["Customer's applications"])
    end
    registry[["Docker registry"]]

    team --> cli
    cli --> models
    cli --> keys
    hub --- models
    hub --- keys
    inf -- "HTTPS + Customer Token<br/>outbound only, no redirect" --> hub
    inf <--> vol
    apps -- "/v1/model/classifier · /v1/model/generative<br/>with API Key" --> inf
    registry -. "Image: software only" .-> inf
```

- **Outbound only:** The Inference Server asks, the Model Hub answers. No port has to be opened at the customer, and every byte comes from our one domain.
- **Two keys:** The **Customer Token** allows the server to download from the Model Hub. The **API Key** allows the customer's applications to use the server.
- **Model and software separate:** The Docker registry delivers only the image. The model comes once from the Model Hub and stays on the volume.

### Flow: first start and restart

```mermaid
sequenceDiagram
    autonumber
    participant I as Inference Server
    participant V as Volume /models
    participant H as Model Hub
    I->>V: Is the Model Version already there?
    alt Restart: already there
        V-->>I: yes
        I->>I: load model, ready after approx. 5 s
    else first start: missing
        I->>H: GET …/assigned: which version?
        H-->>I: v1
        I->>H: GET …/v1/manifest
        H-->>I: files with size and sha256
        loop each file
            I->>H: GET …/v1/files/… (interrupted? continue from there)
            H-->>I: file, sent by the Model Hub itself
            I->>I: check sha256
        end
        I->>V: rename hidden partial folder in one step
        I->>I: load model, ready (locally 10 to 40 s for 1.6 GB)
    end
```

A half-downloaded model is never used: the Model Version's folder appears only once every checksum matches.

### Flow: update without downtime

```mermaid
sequenceDiagram
    participant W as we
    participant H as Model Hub
    participant I as Inference Server
    participant A as Applications
    W->>H: model-hub assign v2
    I->>H: GET …/assigned (every 5 min)
    H-->>I: v2 (previously v1)
    par v1 keeps answering
        A->>I: POST /v1/model/classifier
        I-->>A: answer from v1
    and in the background
        I->>H: download v2, check every sha256
        I->>I: load v2 into memory
    end
    I->>I: switch, one step
    A->>I: POST /v1/model/classifier
    I-->>A: answer from v2
    Note over I: v1 stays on the volume:<br/>rollback = assign v1 again
```

If something fails (Model Hub unreachable, download or loading broken), the old version simply keeps running.

### Flow: a request

```mermaid
flowchart LR
    req(["POST /v1/model/classifier<br/>Authorization: Bearer API Key"]) --> auth{"API Key correct?"}
    auth -- no --> e401["401"]
    auth -- yes --> lim{"within the limits?"}
    lim -- no --> e422["422"]
    lim -- yes --> busy{"model free?"}
    busy -- "not after 30 s" --> e503["503 + Retry-After"]
    busy -- yes --> model["model computes<br/>offline"]
    model --> ok(["200: labels with probability<br/>and Model Version"])
```

Only counts and times are logged, never the customer's texts or the API Key.

The most important terms (in detail in [GLOSSARY.md](GLOSSARY.md)):

| Term | Meaning |
|---|---|
| **Model Version** | a fixed version of a model, e.g. `bart-large-mnli` `v1`; never changes |
| **Manifest** | list of all files of a Model Version with size and sha256 checksum |
| **Customer Token** | a customer's key for downloading from the Model Hub |
| **Assigned Version** | the Model Version a customer should currently use |
| **API Key** | key with which the customer's applications call the Inference Server |

## 2. Prerequisites

- **macOS or Linux** with a shell (bash or zsh)
- **Docker** with Compose v2 (`docker compose version`), at least **4 GB of memory** for Docker; when switching to a new version, two models are loaded for a short time
- **[uv](https://docs.astral.sh/uv/)** (Python package manager; installs Python itself if needed), **curl** and **python3**: only for `./demo.sh` and section 4. The "Docker only" route in section 3 doesn't need them, but needs Docker Engine 26 or newer (`docker version`)
- **about 10 GB of free disk space** (classifier 1.6 GB, language model 1 GB, Docker images around 2 GB, room for further versions)
- free: ports **8080** (Model Hub) and **8000** (Inference Server); other ports with `HUB_PORT` and `INFERENCE_PORT`

## 3. Quick start: one command

```bash
git clone https://github.com/farzamtm/onprem-model-delivery.git
cd onprem-model-delivery
./demo.sh            # shows all commands
./demo.sh up         # sets everything up and starts the Docker containers
```

`./demo.sh up` does the steps from section 4 automatically: it downloads the model (first the language model Qwen2.5-0.5B-Instruct, around 1 GB, only the first time), publishes it in the Model Hub, creates the Customer Token and API Key, assigns the version, starts both services in Docker, waits until the Inference Server is ready, and tests the model: the classifier classifies an example text, the language model answers a question. The first run takes a few minutes (building images, downloading the model), later runs take seconds. The script's output is in English.

**Docker only, without uv, curl and python3:**

```bash
docker compose up -d                                    # prepare, build, start
docker compose logs -f setup inference                  # done at "model ready"
docker compose exec inference cat /run/setup/api_key    # API Key for requests
docker compose down -v                                  # stop and delete everything, downloads included
```

The one-off service `setup` ([`scripts/docker_setup.py`](scripts/docker_setup.py)) does steps 2 to 5 from section 4 in the Model Hub's image: download the model from Hugging Face (fixed revision, safetensors only, size and checksum of every file checked against Hugging Face), publish it as v1, create the Customer Token and API Key, assign v1. Only then do the Model Hub and Inference Server start. It skips steps already done, so a second `docker compose up` takes seconds. Classifier instead of language model: `INFERENCE_MODEL_NAME=bart-large-mnli docker compose up -d`. `setup` exists only for the local run; at the customer only the Inference Server runs ([ADR 0004](docs/adr/0004-download-in-container-only-from-model-hub.md)). Update, rollback and chat are still provided by `./demo.sh`.

**Talking to the model:** An Inference Server always serves one model; `./demo.sh up` starts it with the language model Qwen2.5-0.5B-Instruct (around 1 GB, fixed revision). `./demo.sh chat` always talks to the currently active model and never switches on its own:

- **Language model active:** a chat in the terminal. The conversation is kept until you enter `/reset`. An answer takes a few seconds on the CPU.
- **Classifier active:** you enter a text and get a score per label. `/labels` shows the labels, `/labels finance, complaint, praise` sets new ones, `/multi` allows several labels to fit at once.

`/exit` or Ctrl+D ends the chat. Switching is only possible with `./demo.sh classifier` (bart-large-mnli, 1.6 GB download the first time) and `./demo.sh llm`. Meanwhile the other endpoint answers with `409`.

| Command | What it does |
|---|---|
| `./demo.sh` | shows all commands with a description |
| `./demo.sh up` | sets everything up and starts it: downloads the active model from Hugging Face (only the first time, fixed revision, safetensors only), publishes it as Model Version v1 in the local Model Hub, creates the Customer Token and API Key, assigns v1 to the demo customer, builds and starts both containers and sends a test request. The language model is active at first. Can be run repeatedly: steps already done are skipped. |
| `./demo.sh chat` | talks to the active model in the terminal and never switches on its own. Language model: a chat, the conversation is kept, `/reset` starts over. Classifier: enter text, get a score per label; `/labels` shows or sets the labels, `/multi` lets several fit at once. `/exit` or Ctrl+D ends it. |
| `./demo.sh chat "Text"` | one question to the language model or one text to the classifier (with the default labels), then exits |
| `./demo.sh llm` | serves the language model Qwen2.5-0.5B-Instruct (`/v1/model/generative`); restarts the Inference Server with it, around 1 GB download the first time. While it is active, `/v1/model/classifier` answers with `409`, and `chat` talks to the language model. |
| `./demo.sh classifier` | serves the classifier bart-large-mnli (`/v1/model/classifier`: texts and labels in, score per label out); restarts the server with it, 1.6 GB download the first time. While it is active, `/v1/model/generative` answers with `409`, and `chat` classifies. |
| `./demo.sh update` | rolls out a new Model Version of the active model without downtime: publishes the next version (for the demo, the same files), assigns it and waits until the server has loaded it in the background and switches. Until then the old version answers. Then a test request. |
| `./demo.sh rollback` | assigns again the version before the one currently answering (not below v1). It is still on the server's volume and is only loaded, not downloaded. Then a test request. |
| `./demo.sh status` | shows the active model and where each version is: which one answers, which one is assigned in the Model Hub, which ones are on the server's volume and which ones are published; plus the addresses of both services |
| `./demo.sh down` | stops and removes both containers and the server's model volume. Downloads, published versions, keys and ports stay in `.demo/`, so the next `./demo.sh up` is fast. |
| `./demo.sh clean` | like `down`, and also deletes `.demo/` with everything in it, including the downloads; the next `./demo.sh up` starts from scratch |

**Ports:** The Model Hub uses 8080, the Inference Server 8000. If a port is already taken by another program, the script takes the next free one, says so (e.g. `Port 8080 is taken by another program; the Model Hub uses port 8081.`) and remembers it in `.demo/ports` for `update`, `rollback` and `status`. To fix a port: `HUB_PORT=9080 INFERENCE_PORT=9000 ./demo.sh up`; if it is then taken, the script stops with a message.

All demo data lives in `.demo/` (not in git): downloaded models, Model Hub data, Customer Token, API Key (`.demo/api_key`), the active model and the ports. At the end the script shows the addresses of both services; the examples below assume port 8000 for the Inference Server.

Send a request to the classifier yourself (after `./demo.sh classifier`):

```bash
curl -H "Authorization: Bearer $(cat .demo/api_key)" -H 'Content-Type: application/json' \
  -d '{"texts": ["The delivery was late."], "labels": ["complaint", "praise"]}' \
  http://127.0.0.1:8000/v1/model/classifier
```

Or to the language model (after `./demo.sh up` or `./demo.sh llm`):

```bash
curl -H "Authorization: Bearer $(cat .demo/api_key)" -H 'Content-Type: application/json' \
  -d '{"messages": [{"role": "user", "content": "What is the capital of France?"}], "max_new_tokens": 64}' \
  http://127.0.0.1:8000/v1/model/generative
```

Which of the two endpoints answers depends on the active model; the other one answers with `409`. The chat client of `./demo.sh chat` is in [`scripts/demo_chat.py`](scripts/demo_chat.py).

If you want to understand what happens, go through the steps in section 4 by hand.

## 4. Step by step: try everything locally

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

Both run as Docker containers. The `local-hub` profile also starts the Model Hub from `hub/`; at the customer only the Inference Server runs. (Steps 2 to 6 in one command, Docker only: `docker compose up -d` in the root folder, see section 3.)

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

## 5. Concept: how it would run at the customer

> **Not in operation.** There is no production Model Hub and no customer server. This section describes how the solution would be deployed in the scenario. Only the local flow from sections 3 and 4 has been tried and measured; the Docker images are built into the GitHub Container Registry with every release, but run nowhere.

### What we would do

1. **Run the Model Hub**, with HTTPS on our subdomain (e.g. `models.example.com`). The image is published with every release: `ghcr.io/farzamtm/model-hub:<version>`. Settings and volumes: [hub/README.md](hub/README.md#operating). (Running it on Azure is planned; see [docs/overview.md](docs/overview.md), section 3.)
2. **Publish the model:** `model-hub publish <folder> --model <name> --version <version>`
3. **Create a Customer Token**, only for this customer's models: `model-hub token add --customer <customer> --models <name>`. Hand the key over to the customer securely.
4. **Assign a version:** `model-hub assign --customer <customer> --model <name> --version <version>`

### What would run on the customer's server

Only the Inference Server would run there, as the image `ghcr.io/farzamtm/inference-server:<version>`; the template is [inference/compose.yaml](inference/compose.yaml). Instead of `build: .` you enter the published image there.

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
- **All settings** are in [inference/README.md](inference/README.md#settings).

### What is still missing

For real operation, three things are missing above all (details and reasoning: [docs/overview.md](docs/overview.md), section 8):

- **One API Key per application:** Today all of a customer's applications share one API Key (`INFERENCE_API_KEY`). A leak affects all of them, and a single application can't be blocked. Customer Tokens are already per customer.
- **Rate limits:** Neither the Model Hub nor the Inference Server limits the number of requests. Limits per Customer Token or API Key and for failed logins (`429` with `Retry-After`) would make sense, without ever locking out a valid key.
- **SQLite instead of JSON files:** Customer Tokens and assignments are stored in JSON files with their own lock file. A SQLite file would be the next step; a shared database such as PostgreSQL only with several instances of the Model Hub.

## 6. Using a different model

There are three cases, from smallest to largest.

### Case 1: switch between the two prepared models in the demo

```bash
./demo.sh llm          # language model Qwen2.5-0.5B-Instruct  → /v1/model/generative
./demo.sh classifier   # classifier bart-large-mnli            → /v1/model/classifier
```

The Inference Server restarts with the other model; the first time it is downloaded. After that, `./demo.sh chat` talks to this model (section 3).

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

- **Why a restart:** Unlike case 2, this is a deliberate change. The applications may call a different endpoint afterwards ([ADR 0007](docs/adr/0007-language-model-as-model-version.md)).
- **Memory and speed:** Larger models need more memory, briefly twice as much when switching to a new version, and usually a GPU for usable speed. The Inference Server currently runs on the CPU only.
- **Adding it to the demo:** In `demo.sh`, add an entry to the `model_info` table (Hugging Face repository, fixed revision, size, task, file list) and a command to switch to it.

## 7. Usage: the interfaces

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

In detail, with all fields: [inference/README.md](inference/README.md#api) and [inference/docs/openapi.json](inference/docs/openapi.json).

### Model Hub (at our side, port 8080)

All calls except `/health` need the header `Authorization: Bearer <Customer Token>`. Normally only the Inference Server calls this interface.

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/models` | models this key may download |
| GET | `/v1/models/{model}/versions` | published versions |
| GET | `/v1/models/{model}/assigned` | the version this customer should use |
| GET | `/v1/models/{model}/{version}/manifest` | files with size and sha256 |
| GET | `/v1/models/{model}/{version}/files/{path}` | one file; interrupted downloads can be resumed |

In detail: [hub/README.md](hub/README.md#api).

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

## 8. Common problems

| What you see | Cause | Fix |
|---|---|---|
| Inference Server exits with exit code 5: "assign one … or set INFERENCE_MODEL_VERSION" | no version is assigned to the customer | `model-hub assign …` (step 5); Docker restarts the container by itself |
| Exit code 5 with `401` from the Model Hub | Customer Token wrong or revoked | create a new key and write it to `inference/secrets/hub_token` |
| Model Hub doesn't start: can't read the token file | the container doesn't run as the owner of `hub/data` | `export HUB_UID=$(id -u) HUB_GID=$(id -g)` before `docker compose up` |
| Inference Server doesn't start: `INFERENCE_API_KEY` missing | API Key not set or too short | at least 32 characters, see step 6 |
| Container is *unhealthy* while it is still downloading | the start period isn't long enough for the download | increase `INFERENCE_START_PERIOD` (section 5) |
| `port is already allocated` (manual steps) | port 8080 or 8000 taken | e.g. set `HUB_PORT=8081 INFERENCE_PORT=8001`; `./demo.sh up` finds a free port by itself |
| `./demo.sh`: `Port … is taken` | a fixed `HUB_PORT` or `INFERENCE_PORT` is taken | set a different port or leave out the variable |
| `curl` returns `401` | API Key missing or wrong | header `Authorization: Bearer $INFERENCE_API_KEY` |
| `curl` returns `409` | endpoint doesn't match the model | classifier: `/v1/model/classifier`; language model: `/v1/model/generative` |
| `curl` returns `503` | model is still loading or busy | wait for `/ready`, or try again after `Retry-After` seconds |
| Update doesn't arrive | the server asks only every `INFERENCE_UPDATE_INTERVAL_SECONDS` | wait (default 5 minutes) and look at `docker compose logs inference` |

The exit codes mean: `1` wrong settings · `3` model couldn't be loaded · `4` download failed, a retry is worthwhile · `5` download failed, a human has to change something. More on this: [inference/README.md](inference/README.md#docker).

## 9. Development and tests

Both services are separate uv projects. In every changed project, before a commit:

```bash
cd hub        # or cd inference
uv run ruff check . && uv run ruff format --check . && uv run pytest
```

`pytest` fails below 100 % line and branch coverage. The tests run without network access; the Model Hub is mocked in them.

End-to-end checks with the real model in Docker (they work in a throwaway folder and leave `hub/data` untouched):

```bash
hub/scripts/e2e_hub.sh /tmp/bart-large-mnli                   # Model Hub
inference/scripts/e2e_download.sh /tmp/bart-large-mnli        # download at startup
inference/scripts/e2e_updates.sh /tmp/bart-large-mnli         # updates without downtime
inference/scripts/e2e_generate.sh /tmp/qwen2.5-0.5b-instruct  # language model
```

Releases, versions and rules for pull requests are in [AGENTS.md](AGENTS.md) and [ADR 0008](docs/adr/0008-release-level-from-pr-labels.md).

## 10. Project structure and documentation

```
.
├── README.md            this guide
├── demo.sh              starts everything with one command (section 3)
├── scripts/demo_chat.py chat client for ./demo.sh chat
├── GLOSSARY.md          the domain terms
├── hub/                 Model Hub: code, tests, Dockerfile, compose.yaml
├── inference/           Inference Server: code, tests, Dockerfile, compose.yaml
├── docs/
│   ├── overview.md                               the full write-up: problem, options, trade-offs
│   ├── model-hub.md … zero-downtime-updates.md   per component: what, why, proof
│   ├── model-hosting-options.md                  comparison of the hosting options
│   └── adr/                                      architecture decisions
└── slides/              presentation slides (Marp, instructions in slides/README.md)
```

| Document | Content |
|---|---|
| [docs/model-hub.md](docs/model-hub.md) | Model Hub |
| [docs/inference-server.md](docs/inference-server.md) | Inference Server |
| [docs/docker-model-download.md](docs/docker-model-download.md) | Docker image without the model, download on first start |
| [docs/zero-downtime-updates.md](docs/zero-downtime-updates.md) | updates without downtime, language model |
| [docs/overview.md](docs/overview.md) | full write-up: summary, options, trade-offs, several containers |
| [hub/README.md](hub/README.md), [inference/README.md](inference/README.md) | all settings and details of both services |

## License

[MIT](LICENSE)
