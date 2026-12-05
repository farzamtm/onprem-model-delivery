# Delivering ML models to an on-prem server through one domain

This is the main write-up of the project: the problem, the architecture, each component with its design decisions and proof, the alternatives that were weighed, and what is still missing. The slides are in [`slides/presentation.md`](../slides/presentation.md) (Marp; build steps in [`slides/README.md`](../slides/README.md)).

**Context:** this is a portfolio project. There is no production deployment and no real customer; every number comes from local runs. Where the text talks about operation, customers or Azure, it describes the scenario, not a running system.

Terms follow [`GLOSSARY.md`](../GLOSSARY.md): **Model Hub**, **Model Version**, **Manifest**, **Assigned Version**, **Customer Token**, **Inference Server**, **API Key**.

## Contents

1. [The problem](#the-problem)
2. [Architecture](#architecture)
3. [Model Hub: models privately on our domain](#model-hub-models-privately-on-our-domain)
4. [Inference Server: classify text offline](#inference-server-classify-text-offline)
5. [Docker image without the model](#docker-image-without-the-model)
6. [Updates without downtime](#updates-without-downtime)
7. [A language model as a Model Version](#a-language-model-as-a-model-version)
8. [How it fits the stack: FastAPI, Hugging Face, Docker, Azure](#how-it-fits-the-stack-fastapi-hugging-face-docker-azure)
9. [Alternatives compared](#alternatives-compared)
10. [Trade-offs in operation](#trade-offs-in-operation)
11. [Several containers on one on-prem server](#several-containers-on-one-on-prem-server)
12. [Other operating concerns](#other-operating-concerns)
13. [Limits and next steps](#limits-and-next-steps)
14. [How the work was done](#how-the-work-was-done)

## The problem

- An ML model (500 MB to 12 GB) runs on the customer's server.
- The customer's firewall lets through only the Docker registry and **a single domain** of ours.
- **Until now** the model is inside the Docker image. Every software update sends the whole model again, and the service is unreachable from stopping the old container until the new model is loaded.

The aim: deliver everything through that one domain, and stop resending a model the customer already has, so updates cause little or no downtime.

## Architecture

```
 ours (Azure planned)                           customer's server
┌─────────────────────────────────┐            ┌────────────────────────────────────────┐
│ Model Hub  models.vendor.com    │  HTTPS +   │ Inference Server (image without model) │
│ • Customer Token per customer   │  Customer  │ 1. Start: version on the volume?       │
│ • Manifest with sha256          │  Token     │    no: download, check sha256          │
│ • streams itself, no redirect   │ <───────── │ 2. every 5 min: which version?         │
│ • Assigned Version per customer │  outgoing  │    new: download in background,        │
│ • audit log                     │  only      │    then switch                         │
└─────────────────────────────────┘            │ 3. /v1/model/classifier or             │
                                               │    /v1/model/generative,               │
                                               │    offline, with API Key               │
                                               │ Volume /models/<name>/<version>/       │
   ▲ publish / assign                          └────────────────────────────────────────┘
 we (ML team)                                    ▲ registry: software only
```

| Part | What it is | Proof |
|---|---|---|
| [Model Hub](#model-hub-models-privately-on-our-domain) | `hub/`: FastAPI, a Customer Token per customer, Manifest with sha256, resumable downloads, audit log | [model-hub.md](model-hub.md), 37 of 37 end-to-end checks |
| [Inference Server](#inference-server-classify-text-offline) | `inference/`: FastAPI, zero-shot classification with `bart-large-mnli`, API Key, runs offline | [inference-server.md](inference-server.md) |
| [Docker image without the model](#docker-image-without-the-model) | The image holds no model. On start the server downloads the Model Version from the Model Hub onto a volume | [docker-model-download.md](docker-model-download.md), empty volume → ready in 38 s, restart in 5 s |
| [Updates without downtime](#updates-without-downtime) | The Model Hub sets the **Assigned Version** per customer; the server downloads it in the background and switches without an outage | [zero-downtime-updates.md](zero-downtime-updates.md), 0 failed requests during the switch |
| [Language model](#a-language-model-as-a-model-version) | Qwen2.5-0.5B-Instruct as a Model Version, served via `/v1/model/generative` | [zero-downtime-updates.md](zero-downtime-updates.md#language-model) |

**What changes for an update** (measured with the 1.6 GB model, Docker on a MacBook, local network; Model Hub and Inference Server on the same machine):

| | Before (model in the image) | Now |
|---|---|---|
| **New Model Version** | new image with the model, restart, downtime until the model is loaded | `model-hub assign`; the server downloads in the background and switches: **0 failed requests**. From assignment to switch 7–10 s in two runs, with a check every 3 s. The default is every 5 min, which adds up to 5 min of waiting |
| **Rollback** | pull the old image again and restart | assign the old version again; it's still on the volume: **1 s** in the test, no download (plus the wait for the next check) |
| **New software** | send the image including the model, restart | image **without** the model, restart: **5 s** until ready, the model isn't downloaded again |

## Model Hub: models privately on our domain

**Problem:** models developed locally with Hugging Face have to be hosted privately on our own (sub)domain, with access limited to the customers who may have them.

**Solution:** the Model Hub (`hub/`) is a small FastAPI service. We publish a model with `model-hub publish` as a fixed **Model Version** (e.g. `bart-large-mnli` `v1`); this creates a **Manifest** with the size and sha256 of every file. With `model-hub token add`, each customer gets a **Customer Token** for specific models. A client fetches the Manifest first, then each file.

```
customer's server ──HTTPS + Customer Token──► Model Hub
                                                1. token valid and allowed for this model?
                                                2. send the Manifest (every file with sha256)
                                                3. stream the files itself, never redirect
                                                4. write the download to the audit log
```

**Why it's built this way:**
- **One domain:** the hub streams every file itself; a redirect to Blob Storage would be a second domain, which the firewall blocks.
- **Customer Tokens** are stored only as hashes, compared in constant time, and can be revoked per customer.
- **Published versions** can't be overwritten; a fix is a new version.
- **Only safe file types** (`.safetensors`, `.json`, `.txt`, `.model`, `.md`); pickle files can run code when loaded.
- **Resumable downloads** via HTTP Range; every download is in the audit log with its outcome (`finished`, `aborted`, `failed`).

**Proof:** `hub/scripts/e2e_hub.sh`, 37 of 37 checks: no token or a wrong token 401, a token for another model 403, `../` trick 404, every sha256 matches, a download stopped at 500 MB and resumed with 206, a revoked token gets 401 at once while the hub keeps running. Image 233 MB, non-root, read-only.

**Limits:** files live in a local folder today, Customer Tokens in a JSON file (Azure: see [How it fits the stack](#how-it-fits-the-stack-fastapi-hugging-face-docker-azure)). Details: [model-hub.md](model-hub.md), [ADR 0001](adr/0001-own-model-hub-on-subdomain.md).

## Inference Server: classify text offline

**Problem:** the customer's applications need a small web service that takes text, classifies it with the model and returns the result, without the server ever reaching the internet.

**Solution:** the Inference Server (`inference/`) is a FastAPI service on the customer's server. It loads one Model Version from a local folder and classifies with `facebook/bart-large-mnli` by zero-shot: the caller chooses the labels, so one model fits any labelling need.

```
POST /v1/model/classifier   (with API Key)
{"texts": ["Our invoice #4411 is overdue, please pay within 7 days."],
 "labels": ["technology", "finance", "sports"]}

→ {"model": "bart-large-mnli", "version": "v1",
   "results": [{"labels": [{"label": "finance", "score": 0.91}, …]}]}
```

**Why it's built this way:**
- **Offline:** loads only from the local folder, only safetensors, never with `trust_remote_code`.
- **Starts only with a complete model:** valid Manifest, every file present with the right size.
- **`/health` and `/ready` are separate:** `/health` answers at once, `/ready` only once the model is loaded. The Docker image and updates without downtime build on this.
- **API Key required** (at least 32 characters, compared in constant time); customer texts are never logged.
- **Limits per request** (otherwise 422); one request at a time, 503 with `Retry-After` under load.

**Proof:** "graphics card … 4K games" → technology 0.985; "invoice … overdue" → finance 0.910; no key or a wrong key 401; model loaded in 0.3 s; 0.23 s per text with 3 labels (the first call takes 3 s to warm up).

**Limits:** CPU, one request at a time per container; free labels cost compute (one pass per label). Details: [inference-server.md](inference-server.md), [ADR 0002](adr/0002-zero-shot-classification-api.md).

## Docker image without the model

**Problem:** the Inference Server ships as a Docker image, but the model must not be inside it. On start the container checks whether the model is already there and, if not, downloads it from the Model Hub.

**Solution:** the image holds only code and libraries. On start (`inference-server serve --fetch`) the server looks for the Model Version on the `models` volume. If it's missing, it downloads it from the Model Hub, checks every sha256 and puts it in place in one step.

```
container starts
 ├─ /models/bart-large-mnli/v1 complete? ── yes ──► load the model, ready (5 s)
 └─ no ─► lock file (other containers wait)
        ─► fetch and check the Manifest
        ─► download files into a hidden partial folder, check every sha256
        ─► rename the partial folder in one step ─► load the model, ready (38 s for 1.6 GB)
```

**Why it's built this way:**
- **One image, one command** for the customer; no second container ([ADR 0004](adr/0004-download-in-container-only-from-model-hub.md)).
- **Never half a model:** the model folder appears only once every file matches.
- **Interruptions:** resume via HTTP Range, 5 attempts with growing waits, then exit code 4; Docker restarts and the download continues.
- **Errors that need a person** (wrong Customer Token, unknown version) end with exit code 5. A file whose sha256 fails twice isn't downloaded again on every restart.
- **Only the Model Hub:** no redirects, https only; the Customer Token is a Docker secret and never logged.
- **Hardened container:** non-root, read-only, no capabilities.

**Proof:** `inference/scripts/e2e_download.sh`: 0 model files in the image (1.64 GB); empty volume → ready in 38 s; restart in 5 s with no download; `docker stop` in the middle of the download takes 0.7 s, and the next start resumes from the last byte; a wrong token and a tampered file are refused (exit code 5).

**Limits:** with a pinned version (`INFERENCE_MODEL_VERSION`), a model update still needs a restart; [updates without downtime](#updates-without-downtime) solve that for servers that follow the Assigned Version. Details: [docker-model-download.md](docker-model-download.md).

## Updates without downtime

**Problem:** a new Model Version should go live without an outage: the old version keeps answering while the new one downloads in the background.

**Solution:** on the Model Hub we set the **Assigned Version** per customer (`model-hub assign --customer acme --model bart-large-mnli --version v2`). The Inference Server asks every 5 min. When the answer changes, it downloads the new version next to the running one, loads it in a background thread, and then switches in one step.

```
model-hub assign v2 ──► Model Hub
                          ◄── every 5 min: GET …/assigned ── Inference Server
                          ──► "v2" ≠ v1:  download and check v2   ┐ v1 keeps
                                          load v2 into memory     ┤ answering
                                          switch                  ┘ every request
                                          delete older versions except v1
```

**Why it's built this way:**
- **One container** as with a pinned version, no proxy; `/ready` stays 200 throughout ([ADR 0006](adr/0006-inference-server-switches-model-versions-in-process.md)).
- **The server asks,** because the firewall allows only outgoing connections; the Customer Token is enough for that ([ADR 0005](adr/0005-model-hub-assigns-model-versions.md)).
- **A request keeps its version:** it's answered by the version it started with, and the answer names that version.
- **Rollback without a download:** the previous version stays on the volume; assigning it again only loads it.
- **Failures stay harmless:** if the hub is unreachable or the download or loading fails, the old version keeps serving.
- **Customers who don't want automatic updates** pin `INFERENCE_MODEL_VERSION`.

**Proof:** `inference/scripts/e2e_updates.sh` under constant load: switch v1 → v2 with 0 failed requests; rollback in 1 s with no download; restart without network; a broken v4 isn't taken over, v3 keeps serving, the container doesn't restart.

**Limits:** twice the memory for a moment during a switch; new software is still a short restart. Details: [zero-downtime-updates.md](zero-downtime-updates.md).

## A language model as a Model Version

**Problem:** a zero-shot classifier is a modest model. The same delivery should work for something more interesting, such as a language model, without a second pipeline.

**Solution:** Qwen2.5-0.5B-Instruct (Apache-2.0, 988 MB of safetensors) is a Model Version like any other; nothing changes in the Model Hub or the Manifest. The model's `config.json` decides: a language model gets `POST /v1/model/generative` (chat messages in, answer out), a classifier `/v1/model/classifier`; the other endpoint answers 409. The same request gives the same answer by default ([ADR 0007](adr/0007-language-model-as-model-version.md)).

**Proof:** `inference/scripts/e2e_generate.sh`: answer "Please pay our invoice #4411 by the end of the next business day.", 4–5 s on CPU, switch under load without errors, no texts in the log.

**Limits:** the language model is slow on CPU (see [Trade-offs](#trade-offs-in-operation)). Details: [zero-downtime-updates.md](zero-downtime-updates.md#language-model).

## How it fits the stack: FastAPI, Hugging Face, Docker, Azure

The scenario's stack is FastAPI, Hugging Face, Docker and Azure. Everything except Azure is built and proven locally.

| Component | How the solution uses it | Status |
|---|---|---|
| **FastAPI** | Model Hub and Inference Server are FastAPI services with an OpenAPI description (`hub/docs/openapi.json`, `inference/docs/openapi.json`; a test checks they're current). | done |
| **Hugging Face** | Models are plain `save_pretrained()` folders loaded with `transformers`, only from the local folder (`local_files_only`, `HF_HUB_OFFLINE`), only from `safetensors`, never with `trust_remote_code`. A model a team develops locally with Hugging Face is published unchanged: `model-hub publish <folder> --model … --version …`. | done |
| **Docker** | A slim image each for the Model Hub (233 MB) and the Inference Server (1.64 GB, almost all CPU torch). Runs as non-root, with a read-only filesystem and no capabilities. Models live on a volume, the Customer Token is a Docker secret. Images are published to `ghcr.io` with every release. | done |
| **Azure** | The Model Hub stores files behind one interface (`storage.py`), today in a local folder. Planned: Azure Blob Storage (private), running on Azure Container Apps with HTTPS on our subdomain, images in Azure Container Registry. The Model Hub streams from Blob Storage instead of redirecting to it, so customers only ever see our one domain. | **next step** |

**Status:** the Azure part is designed, not built. The solution could be proven completely locally, and the storage interface is cut so that Azure Blob is added in one place.

Besides Blob storage, running on Azure still needs:

| Topic | Today | Needed on Azure |
|---|---|---|
| **Customer Tokens and Assigned Versions** | JSON files next to the models, writes guarded by a local lock file (`fcntl`, `hub/src/model_hub/jsonstore.py`). That only works while **one** Model Hub instance uses the files. | A database (e.g. Azure Table Storage or PostgreSQL), or deliberately one instance. Only then can Container Apps run several instances. |
| **Secrets** | environment variables and files. | Azure Key Vault; access to Blob Storage through a Managed Identity instead of keys. |
| **HTTPS on our subdomain** | plain http locally. | Custom domain in Container Apps with a managed certificate. |
| **Rate limits** | none: neither the Model Hub nor the Inference Server limits requests (see [Limits and next steps](#limits-and-next-steps)). | Limits per Customer Token and for failed logins; with several instances a shared counter (e.g. Azure Cache for Redis) or limits at the entrance (Front Door/WAF). |
| **Outgoing traffic costs** | – | Every download passes through the Model Hub: 12 GB × number of customers × number of versions. Outgoing traffic from Azure is charged per GB; it belongs in the cost estimate. |

## Alternatives compared

The problem has three points where a choice has to be made. Each had several workable options.

### Where do the models live? ([ADR 0001](adr/0001-own-model-hub-on-subdomain.md))

| Option | Advantages | Drawbacks |
|---|---|---|
| **A. Our own Model Hub + private Blob Storage** ✅ | One domain, a Customer Token per customer that can be revoked on its own, audit log, full control over versions. Built only from parts of our stack. | One more service to run; all downloads pass through the hub (bandwidth). |
| **B. Blob Storage with SAS links** | Almost no code, cheap, scales. | SAS links point to `*.blob.core.windows.net` (a second domain). A single link can't be revoked on its own. No download log per customer. |
| **C. Hugging Face–compatible hub** | `from_pretrained()` works unchanged. | We'd copy internal Hugging Face APIs that can change without notice. More effort. |
| **D. Model as an OCI artifact in the Docker registry (ORAS)** | Needs **no** extra domain at all; versions and layers come from the registry. | The customer's registry must support OCI artifacts; access only as fine-grained as registry accounts; an extra tool. The scenario calls for a (sub)domain of our own. |
| **E. Private repository on huggingface.co** | No effort. | A second domain, and the model leaves our infrastructure. |

Only A meets every requirement. **D is the most interesting alternative** if the customer's registry is open anyway and we aren't granted a domain of our own. Full comparison: [model-hosting-options.md](model-hosting-options.md).

### How does the model get into the container? ([ADR 0004](adr/0004-download-in-container-only-from-model-hub.md))

| Option | Advantages | Drawbacks |
|---|---|---|
| Model in the image (until now) | One artifact, starts at once. | Every update sends the model; images up to 13 GB. |
| **Download in the server's container before it serves** ✅ | One image, one command for the customer. If the download breaks off, Docker restarts and the download continues. | The serving image contains an HTTP client (only for the Model Hub). |
| Init container downloads, then the server starts | No network code in the serving image. | Two images and a start order to maintain. The better choice on Kubernetes. |
| Copy the model onto the server by hand | No network needed. | Error-prone, no sha256 proof, someone needs access to the server. |

### How to update without downtime? ([ADR 0005](adr/0005-model-hub-assigns-model-versions.md), [ADR 0006](adr/0006-inference-server-switches-model-versions-in-process.md))

| Option | Advantages | Drawbacks |
|---|---|---|
| **Switch inside the running process** ✅ | One container as before, no proxy. `/ready` stays 200 throughout, no request is lost. Rollback without a download. | Two models in memory during the switch. Only Model Versions, not new software, change without downtime. |
| Blue-green: second container + reverse proxy | Also changes software without downtime; models in separate processes. | The customer runs a proxy and a coordinator. The natural way on Kubernetes (rolling update with a readiness probe). |
| Download in the background, then restart the container | Simple, never two models in memory. | The restart is downtime: 5–7 s for 1.6 GB (measured), minutes for 12 GB (estimated). |

**Who decides which version runs?** The Model Hub says, the server asks (polling). The firewall allows only outgoing connections, so pushing to the customer is impossible. The Customer Token is enough to ask; no new secret and no open port at the customer are needed.

## Trade-offs in operation

| Trade-off | What it means | How it's handled |
|---|---|---|
| **The Model Hub is a service of its own** | We run, monitor and patch it. If it's down, nobody can download anew. | Running Inference Servers aren't affected: they keep answering with the model on their volume, and restarts don't need the Model Hub. Updates wait for the next check. |
| **Bandwidth through the hub** | Every byte passes through our service; 12 GB × many customers loads it. | Downloads are resumable and happen once per version. When it grows: Azure Front Door **on the same domain** in front of the hub. |
| **Twice the memory during a switch** | Both models are loaded for a moment: a 12 GB model needs about 24 GB. | Plan memory for it. If the process is killed for lack of memory (OOM), it starts on the old version; a marker file prevents a restart loop. |
| **The first start takes as long as the download** | 12 GB over 50 Mbit/s ≈ 32 min, with no service in that time. | Once only; afterwards the model is on the volume. Set `INFERENCE_START_PERIOD` per site so Docker doesn't mark the container *unhealthy*. |
| **New software is still a restart** | Only Model Versions change without downtime. | The restart is short (5–7 s) because the model is already on the volume. No downtime at all only with two containers (blue-green, see [Alternatives](#how-to-update-without-downtime-adr-0005-adr-0006)). |
| **Automatic updates are a risk** | A wrong assignment reaches all of the customer's servers at their next check. | Rollback: assign the old version, effective at the next check (default every 5 min), no download. A shorter interval makes updates and rollbacks faster but costs more requests. Customers who want to decide themselves pin `INFERENCE_MODEL_VERSION`. Before `assign`, `inference-server evaluate` measures a classifier on a test dataset and fails if it's worse than the running version. Later: canary (one server first). |
| **CPU inference** | One request at a time per container. Classification: 0.23 s per text directly on the MacBook, about 1 s per request in Docker (3 labels). Language model: 4–5 s for 20 tokens in Docker. | Limits per request; 503 with `Retry-After` under load. More throughput: several containers or a GPU (see [Limits and next steps](#limits-and-next-steps)). |
| **Simple data storage** | Customer Tokens and Assigned Versions are JSON files at the Model Hub, with a local lock file. | Enough for a handful of customers and **one** Model Hub instance. For several instances or more customers, move to a database (see [How it fits the stack](#how-it-fits-the-stack-fastapi-hugging-face-docker-azure)). |
| **Safety over convenience** | Only `safetensors`, no `trust_remote_code`, no redirects, https only. Some models can't be delivered this way. | Deliberate: a pickle model can run code when loaded. Extend only with formats that can't run code. |
| **Manifest rules twice** | Model Hub and Inference Server check the same rules, each with its own code. | A drift test fails as soon as they differ. |

## Several containers on one on-prem server

Typical cases: several models (classifier **and** language model), several copies of the same model for throughput, or our containers next to other vendors' services.

| Factor | What happens without planning | What the solution already does | What should be set up as well |
|---|---|---|---|
| **CPU** | torch uses **all** cores in every container. Three containers on 16 cores fight over the same cores and together get slower than one. | One request at a time per container. | Per container `cpus:` (or `cpuset`) in compose and a matching `OMP_NUM_THREADS`, e.g. 3 containers × 5 threads on 16 cores. Today `compose.yaml` sets no limit. |
| **Memory** | Each container loads its own model. During a switch each needs twice as much for a moment. If all switch at once, memory runs out and the kernel kills processes. | After being killed for lack of memory (OOM), the server starts on the old version, without a loop. | `mem_limit` per container = 2 × model + headroom. The sum of the **peaks** must fit, not just normal operation. Stagger switches (a different check interval per container, or later a random delay). |
| **Shared volume** | Two containers download the same 12 GB twice; one deletes a version the other needs. | A lock file: only one downloads, the other waits and uses the result. Only folders with a valid Manifest are deleted. | If containers on one volume pin different versions: `INFERENCE_DELETE_OLD_VERSIONS=false`. |
| **Disk** | Up to three versions per model (previous, current, new one downloading). | Space is checked before downloading ("need X GB, Y GB free"). | Plan space for 3 × the largest models, plus Docker images and logs. |
| **Ports and load balancing** | Several copies need different ports, and the customer's applications have to spread requests across them. | Each container listens on `127.0.0.1:<port>`. | For several copies of one model, a reverse proxy (nginx, Traefik) in front with a health check on `/ready`; it passes a 503 on to the next copy. |
| **GPU** (if present) | Containers share a GPU without coordination; one large model blocks its memory. | – (CPU image today) | Assign GPUs per container (`device_ids`), MIG partitions on A100/H100; a separate GPU image. |
| **Network to the Model Hub** | Each container checks every 5 min; parallel downloads share the customer's line. | Only one download per volume; a check is one small request. | Nothing needed for a few containers. |
| **Secrets** | One API Key shared by all applications; a leak affects all of them. | An API Key per Inference Server; the Customer Token as a Docker secret, never logged. | A separate Inference Server or API Key per application. A Customer Token per server, so one server can be revoked on its own. |
| **Logs and monitoring** | Logs of several containers are hard to tell apart; logs fill the disk. | One format with UTC time, request id and Model Version, never customer texts. | Log rotation (`max-size`, `max-file`), a central collector; a health check per container. |
| **Isolation** | A crashing or memory-hungry container affects the others. | Containers run as non-root, read-only, without capabilities. | Limits as above; separate Docker networks per service if needed. |

**Rule of thumb:** plan memory first (the sum of the peaks during switches), then split the CPU cores, and only then add copies for throughput. On a large server with many containers, a small orchestrator (e.g. k3s) pays off: resources, rolling updates and load balancing are built in.

## Other operating concerns

- **Monitoring:** `/ready` reports the Model Version and its `task`. Still missing: metrics (requests, latency, 503 rate, switches), e.g. via Prometheus, and a report back to us of which version each customer actually serves. The Model Hub's audit log already shows which Customer Token asked last and which version it was told; with one Customer Token per server, that's one server.
- **Security and supply chain:** every file checked with sha256, dependencies with `pip-audit`, images scanned with Trivy, GitHub Actions pinned to commit SHAs. Next step: **sign** the Manifest (e.g. Sigstore/cosign), so that even a compromised hub can't deliver a foreign model; pin base images by digest.
- **Data protection:** customer texts and language-model answers are never logged, only counts and timings. The model runs entirely at the customer's site; the data never leaves their server.
- **Licenses:** according to their model cards, [`facebook/bart-large-mnli`](https://huggingface.co/facebook/bart-large-mnli) is MIT and [`Qwen/Qwen2.5-0.5B-Instruct`](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct) is Apache-2.0; both allow commercial use. Check before `publish` for every new model.
- **Proxy at the customer:** supported through `HTTPS_PROXY`. TLS inspection at the customer needs their CA in the container.
- **Recovery:** Model Versions never change, so a lost volume is simply downloaded again. On our side, Blob Storage (with soft delete) and the tokens file need backups.
- **Release process:** a label on each PR sets the version of the Model Hub and the Inference Server; merging creates the release, changelog and image ([ADR 0008](adr/0008-release-level-from-pr-labels.md)). Model Versions are separate from this and never change.

## Limits and next steps

**Model quality**

- **Own data instead of zero-shot:** a classifier fine-tuned on customer data with fixed labels is more accurate and faster than zero-shot (one pass per text instead of one per label). It ships as a new Model Version, with no change to the pipeline.
- **Evaluation dataset before every `assign` (built, for classifiers):** `inference-server evaluate` runs the new and the running Model Version over the same dataset (`inference/eval/classifier-sample.jsonl`, 40 made-up texts, 8 per label) and exits with code 6 if the new one gets fewer right or is below `--min-accuracy`. `bart-large-mnli`: 38 of 40 right (0.95). For a real customer, a few hundred of their texts, labelled by people, replace the sample set. `model-hub assign` checks nothing itself; whoever assigns runs `evaluate` first ([ADR 0009](adr/0009-evaluate-before-assign-on-our-side.md)). Language models have no measure yet.
- **Larger language model:** the pipeline is built for 12 GB. A Qwen2.5-7B or a Llama-style model uses the same code but needs a GPU for usable speed.
- **Feedback from operation:** customers flag wrong results; these become new training and test data (no texts in our logs, only through an explicit channel).

**Speed and cost**

- **GPU image** for customers with a GPU; for language models a dedicated server (vLLM, TGI) with batching and streaming when throughput matters ([ADR 0007](adr/0007-language-model-as-model-version.md)).
- **Quantization / ONNX:** smaller models (int8) and a smaller image without full torch. Less memory, faster on CPU, usually with little loss of quality; measure it with the evaluation dataset.
- **Streaming answers** (server-sent events) for long language-model answers.

**Pipeline**

- Azure Blob Storage and Container Apps (see [How it fits the stack](#how-it-fits-the-stack-fastapi-hugging-face-docker-azure)), Azure Front Door on the same domain for bandwidth.
- **Staged rollouts:** one server or one customer first, then all; roll back automatically if the error rate rises.
- **Delta updates (not built yet):** today every new Model Version downloads all its files. The Manifest knows the sha256 of every file; if only the tokenizer changes, only it would need to be sent.
- **Signed Manifests** (see [Other operating concerns](#other-operating-concerns)) and a database for Customer Tokens and Assigned Versions (see [How it fits the stack](#how-it-fits-the-stack-fastapi-hugging-face-docker-azure); first step below).

**Security and access (not built yet)**

- **One API Key per application:** today each Inference Server has exactly one API Key (`INFERENCE_API_KEY`), shared by all of the customer's applications. A leak exposes all of them, and one application can't be locked out on its own. Better: several named API Keys (e.g. `crm`, `webshop`), stored only as hashes, revocable one by one (`inference-server key add/revoke`), with the calling application named in the log. Customer Tokens are already per customer and revocable one by one.
- **Rate limits:** neither the Model Hub nor the Inference Server limits requests today. Model Hub: a limit per Customer Token (one customer can't use up the hub for everyone else) and one for failed logins per client IP (slows down guessing tokens; hopeless at 256 bits, but it saves load and shows up in the log). Inference Server: a limit per API Key. Both answer `429` with `Retry-After`. Important: block only **failed** attempts, never a valid key, or one server with a revoked token locks out all the others behind the same NAT IP. With several instances, the counter belongs in a shared store (e.g. Redis) or at the entrance (Front Door/WAF).
- **SQLite instead of JSON files:** Customer Tokens and Assigned Versions are JSON files with our own lock file today (`jsonstore.py`). One SQLite file (standard library, no new dependency) replaces the lock file and re-reading with transactions, and the Model Hub can open it read-only. That's enough for one instance; several need a shared database such as PostgreSQL (see [How it fits the stack](#how-it-fits-the-stack-fastapi-hugging-face-docker-azure)). The same applies to per-application API Keys on the Inference Server.

## How the work was done

- **Small, measurable steps:** each capability came as its own PR with a plain description and **proof from a real run** (end-to-end scripts in `hub/scripts/` and `inference/scripts/` that check every result and fail on any difference).
- **Quality checked automatically:** CI on every PR with ruff, pytest at **100% line and branch coverage** (today 223 tests in the Model Hub, 313 in the Inference Server), `pip-audit` and Trivy. Tests run without network access; the Model Hub is mocked in them.
- **Decisions on record:** nine ADRs in [`docs/adr/`](adr/) with the rejected alternatives. A glossary keeps the terms the same in code, docs and commits.
- **Releases without manual steps:** a label on the PR sets the version; changelog, tag, GitHub release and image are created on merge.
