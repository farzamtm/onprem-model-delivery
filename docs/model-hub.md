# Model Hub

**Purpose:** host our models privately on our own (sub)domain, protected by tokens, so on-prem servers can download them instead of getting them inside the Docker image.

**Result:** a small service, the **Model Hub** (`hub/`). It stores each model version once, checks a password-like token per customer, and streams files from **one domain only**. Tested end to end with `facebook/bart-large-mnli` (1.6 GB).

## How it works

```
on-prem server ──HTTPS + token──► Model Hub (models.vendor.com)
                                     1. is the token valid, and allowed for this model?
                                     2. send the file list with checksums (Manifest)
                                     3. stream the files itself, never redirect
                                     4. write who downloaded what to the log
```

The customer's server asks for a specific **Model Version** (e.g. `bart-large-mnli` `v1`), downloads only what it doesn't have yet, can resume a broken download, and checks every file against its checksum.

## Why it's built this way

| Decision | Why |
|---|---|
| **Our own small hub** instead of plain cloud storage or Hugging Face | It's the only option that keeps everything on one domain *and* lets us switch off one customer instantly. Full comparison: [model-hosting-options.md](model-hosting-options.md), decision: [ADR 0001](adr/0001-own-model-hub-on-subdomain.md). |
| **The hub streams files, never redirects** | A redirect to cloud storage is a second domain, which the customer's firewall blocks. |
| **Fixed versions + Manifest (sha256 per file)** | Updates download only new versions; the customer can prove nothing was broken or tampered with. |
| **Published versions can't be overwritten** | What a customer installed can always be reproduced. Fixes become a new version. |
| **One token per customer, revocable alone** | If a token leaks or a contract ends, we switch off that customer without affecting others. |
| **Tokens stored only as hashes, in a JSON file** | Stealing the file doesn't reveal any token. A file is simple and enough for a handful of customers. |
| **Every download logged, start and end** | The audit log shows who downloaded which file, and whether it `finished`, was `aborted` by the client or `failed`, with bytes sent. Only `finished` proves the customer got the whole file. |
| **Resumable downloads (HTTP Range)** | Models are up to 12 GB; a broken connection shouldn't restart from zero. |
| **Only safe file types** (`.safetensors`, `.json`, `.txt`, `.model`, `.md`) | Pickle files (`.bin`, `.pt`, …) can run hidden code when loaded. |
| **Each file listed once; never `manifest.json` itself** (letter case ignored) | Clients save the Manifest as `manifest.json`, and on macOS and Windows `A.json` and `a.json` are the same file. Publishing skips an old `manifest.json` in the folder (e.g. a downloaded Model Version). Manifests published before this rule still load: the stale entry is dropped. The Inference Server applies the same rule. |
| **Storage behind one interface** | Runs on a local folder today; Azure Blob can be added in one place later. |
| **Assigned Version per customer and model** (`model-hub assign`, `GET /v1/models/{model}/assigned`) | Inference Servers ask the hub which Model Version to serve and switch to it; rolling back is assigning the old one again. Kept in a JSON file next to the tokens, re-read on change, so no restart and no new volume. Only published versions can be assigned. |
| **Small Docker image, no model inside** | 233 MB. Models and tokens are mounted from outside, read-only. |

## How to run it

See [hub/README.md](../hub/README.md) for all commands. In short:

```bash
cd hub
uv run model-hub publish <model-folder> --model bart-large-mnli --version v1
uv run model-hub token add --customer acme --models bart-large-mnli   # prints the token once
export HUB_UID=$(id -u) HUB_GID=$(id -g)
docker compose up -d --build                                          # http://127.0.0.1:8080
```

## API documentation

- **Interactive:** with the hub running locally, open `http://127.0.0.1:8080/docs` (click *Authorize*, paste a token, try each endpoint). Also `/redoc`.
- **In the repo:** [hub/docs/openapi.json](../hub/docs/openapi.json). Import it into Postman or view it in any OpenAPI viewer. A test fails if it ever differs from the code.
- **Short table:** the *API* section of [hub/README.md](../hub/README.md).

The interactive pages are **off by default** in the Docker image, so the customer-facing hub doesn't advertise its endpoints. `compose.yaml` turns them on for local use (`MODEL_HUB_API_DOCS=true`).

## Proof that it works

`hub/scripts/e2e_hub.sh` runs the whole flow in Docker from an empty data folder. It checks every result and fails if anything is off. Latest run: **37 checks, 37 passed**.

```text
Publish v1 (6 files, 1.6 GB)            PASS   again → refused, with a .bin file → refused
Tokens file                             PASS   private (600), no plain token inside
Container                               PASS   233 MB, own user, read-only filesystem, no capabilities
API docs                                PASS   compose 200, plain image 404

No token / wrong token                  PASS   401 / 401
Token for another model                 PASS   403
Unknown version / ../ trick / non-file  PASS   404 / 404 / 404

Download all 6 files, check sha256      PASS   all match the Manifest
  weights stopped at 500 MB             PASS   206, resumed: 206 with the remaining 1,129,437,147 bytes
Range past the end / redirects          PASS   416 / none
Token revoked, hub still running        PASS   200 before → 401 after
Audit log                               PASS   missing, wrong and forbidden tokens, and every download

```

A revoked token stops working within a second. Docker Desktop on macOS passes file changes to the container with a short delay (we measured up to 0.4 s); inside the hub the change applies on the next request.

Also: 150 automated tests with 100% coverage, run on every PR together with a dependency audit (pip-audit) and an image scan (Trivy).

## Problems found and fixed along the way

- **Image scan:** a known security hole in a system library of the base image. Fixed by applying security updates during the build.
- **End-to-end test:** the first version only printed results, so a too-early revoke check still said "passed". It now checks every result and waits briefly for revokes.
- **Code review:** on Linux the container couldn't read the private token file; requests without a token weren't logged; one way of starting the hub lost the log; dangerous file types like `.joblib` got through. All fixed, each with a test.

## Limits and next steps

- **Azure:** files are on a local folder; next is Azure Blob storage and deployment to Azure Container Apps with HTTPS on our subdomain.
- **Bandwidth:** every download passes through the hub. For many customers, put Azure Front Door in front of it on the same domain.
- **Tokens:** the JSON file suits a few customers. Next step: SQLite (transactions instead of the lock file, read-only for the hub); PostgreSQL once several hub instances run.
- **Rate limits:** none yet. A limit per Customer Token and one for failed logins per client IP (`429` with `Retry-After`, never blocking a valid token) would keep one customer from using up the hub and slow down token guessing.
- **Built on top of it:** the Inference Server downloads its Model Version from this hub on first start ([docker-model-download.md](docker-model-download.md)) and updates without downtime ([zero-downtime-updates.md](zero-downtime-updates.md)).
