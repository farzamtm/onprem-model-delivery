# On-Prem ML: deliver models over one domain, update without downtime

[![Model Hub CI](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/hub-ci.yml/badge.svg)](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/hub-ci.yml)
[![Inference Server CI](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/inference-ci.yml/badge.svg)](https://github.com/farzamtm/onprem-model-delivery/actions/workflows/inference-ci.yml)
![Coverage](https://img.shields.io/badge/coverage-100%25%20line%20%2B%20branch-brightgreen)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)

An ML model has to run on a customer's own server, and that server's firewall lets through only the Docker registry and **one** of our domains. No Hugging Face, no Blob Storage, no CDN. This project solves that by delivering the model separately from the software: a private **Model Hub** on our domain serves fixed Model Versions, and an **Inference Server** at the customer downloads its Model Version once, checks every file and serves predictions offline.

![Architecture: the Inference Server on the customer's server pulls Model Versions over HTTPS from the Model Hub on our one domain; the Docker registry delivers only the software](docs/img/architecture.svg)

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
4. [Going further](#4-going-further)
5. [Development and tests](#5-development-and-tests)
6. [Project structure and documentation](#6-project-structure-and-documentation)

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
- **[uv](https://docs.astral.sh/uv/)** (Python package manager; installs Python itself if needed), **curl** and **python3**: only for `./demo.sh` and the [step-by-step guide](docs/getting-started.md#1-step-by-step-try-everything-locally). The "Docker only" route in section 3 doesn't need them, but needs Docker Engine 26 or newer (`docker version`)
- **about 10 GB of free disk space** (classifier 1.6 GB, language model 1 GB, Docker images around 2 GB, room for further versions)
- free: ports **8080** (Model Hub) and **8000** (Inference Server); other ports with `HUB_PORT` and `INFERENCE_PORT`

## 3. Quick start: one command

```bash
git clone https://github.com/farzamtm/onprem-model-delivery.git
cd onprem-model-delivery
./demo.sh            # shows all commands
./demo.sh up         # sets everything up and starts the Docker containers
```

`./demo.sh up` does the steps of the [step-by-step guide](docs/getting-started.md#1-step-by-step-try-everything-locally) automatically: it downloads the model (first the language model Qwen2.5-0.5B-Instruct, around 1 GB, only the first time), publishes it in the Model Hub, creates the Customer Token and API Key, assigns the version, starts both services in Docker, waits until the Inference Server is ready, and tests the model: the classifier classifies an example text, the language model answers a question. The first run takes a few minutes (building images, downloading the model), later runs take seconds. The script's output is in English.

**Docker only, without uv, curl and python3:**

```bash
docker compose up -d                                    # prepare, build, start
docker compose logs -f setup inference                  # done at "model ready"
docker compose exec inference cat /run/setup/api_key    # API Key for requests
docker compose down -v                                  # stop and delete everything, downloads included
```

The one-off service `setup` ([`scripts/docker_setup.py`](scripts/docker_setup.py)) does steps 2 to 5 of the [step-by-step guide](docs/getting-started.md#1-step-by-step-try-everything-locally) in the Model Hub's image: download the model from Hugging Face (fixed revision, safetensors only, size and checksum of every file checked against Hugging Face), publish it as v1, create the Customer Token and API Key, assign v1. Only then do the Model Hub and Inference Server start. It skips steps already done, so a second `docker compose up` takes seconds. Classifier instead of language model: `INFERENCE_MODEL_NAME=bart-large-mnli docker compose up -d`. `setup` exists only for the local run; at the customer only the Inference Server runs ([ADR 0004](docs/adr/0004-download-in-container-only-from-model-hub.md)). Update, rollback and chat are still provided by `./demo.sh`.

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

If you want to understand what happens, go through the [steps by hand](docs/getting-started.md#1-step-by-step-try-everything-locally).

## 4. Going further

Everything beyond the quick start is in [docs/getting-started.md](docs/getting-started.md):

- [Step by step](docs/getting-started.md#1-step-by-step-try-everything-locally): each step of `./demo.sh up` by hand, then an update without downtime and a rollback
- [How it would run at the customer](docs/getting-started.md#2-concept-how-it-would-run-at-the-customer): what we would operate, what runs on the customer's server, what is still missing
- [Using a different model](docs/getting-started.md#3-using-a-different-model)
- [The interfaces](docs/getting-started.md#4-usage-the-interfaces) of the Inference Server, the Model Hub and the `model-hub` CLI
- [Common problems](docs/getting-started.md#5-common-problems)

## 5. Development and tests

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

## 6. Project structure and documentation

```
.
├── README.md            this guide
├── demo.sh              starts everything with one command (section 3)
├── scripts/demo_chat.py chat client for ./demo.sh chat
├── GLOSSARY.md          the domain terms
├── hub/                 Model Hub: code, tests, Dockerfile, compose.yaml
├── inference/           Inference Server: code, tests, Dockerfile, compose.yaml
├── docs/
│   ├── getting-started.md                        every step by hand, operation, interfaces, problems
│   ├── overview.md                               the full write-up: problem, options, trade-offs
│   ├── model-hub.md … zero-downtime-updates.md   per component: what, why, proof
│   ├── model-hosting-options.md                  comparison of the hosting options
│   └── adr/                                      architecture decisions
└── slides/              presentation slides (Marp, instructions in slides/README.md)
```

| Document | Content |
|---|---|
| [docs/getting-started.md](docs/getting-started.md) | every step by hand, how it would run at a customer, interfaces, common problems |
| [docs/model-hub.md](docs/model-hub.md) | Model Hub |
| [docs/inference-server.md](docs/inference-server.md) | Inference Server |
| [docs/docker-model-download.md](docs/docker-model-download.md) | Docker image without the model, download on first start |
| [docs/zero-downtime-updates.md](docs/zero-downtime-updates.md) | updates without downtime, language model |
| [docs/overview.md](docs/overview.md) | full write-up: summary, options, trade-offs, several containers |
| [hub/README.md](hub/README.md), [inference/README.md](inference/README.md) | all settings and details of both services |

## License

[MIT](LICENSE)
