# Docker image without the model, downloaded on first start

**Purpose:** the Inference Server runs in Docker, but the model is not shipped inside the image; it comes from our (sub)domain. On start, the container checks whether the model is already there; if not, it downloads it from the Model Hub.

**Result:** the Inference Server image (`inference/Dockerfile`) holds code and libraries only. On start, `inference-server serve --fetch` looks for the configured Model Version on the `models` volume. If it's missing, the server downloads it from the Model Hub, checks every sha256, puts it in place and serves. A restart with the model already on the volume contacts nobody and is ready in 5–7 seconds.

## How it works

```
docker compose up  ──►  Inference Server container (image: no model)
                          │
                          │ 1. /models/bart-large-mnli/v1 complete?  ── yes ──► 5.
                          │ 2. lock /models/bart-large-mnli/.v1.lock (other containers wait)
                          │ 3. GET  /v1/models/bart-large-mnli/v1/manifest   ┐  Customer Token,
                          │    check names, paths, file types, safetensors   │  https only,
                          │ 4. GET  …/files/<path> for every file            │  no redirects
                          │    into /models/bart-large-mnli/.v1.partial/     ┘  ──► Model Hub
                          │    resume cut-off files (Range), check each sha256     (our one domain)
                          │    all match → rename .v1.partial → v1 (one step)
                          │ 5. load the model offline, serve; /ready → 200
                          ▼
              volume "models"   /models/<name>/<version>/manifest.json + files
```

The model folder exists only when it's complete. A crash, a full disk or a killed container leaves only the hidden partial folder, and the next start resumes from it.

### Files

```
inference/
├── Dockerfile                       image without model, non-root, CMD serve --fetch
├── compose.yaml                     volume, Customer Token as Docker secret, local-hub profile
├── .dockerignore
├── scripts/e2e_download.sh          the end-to-end proof below
├── src/inference_server/
│   ├── download.py                  new: the download step
│   ├── cli.py                       new: `fetch` command, `serve --fetch`
│   └── config.py                    new: hub URL, Customer Token, model name and version
└── tests/
    ├── fake_hub.py                  a mocked Model Hub with Range support and failure injection
    ├── test_download.py             download, resume, retries, checksums, redirects, lock
    └── test_hub_rules.py            fails if the copied Manifest rules drift from the hub's
```

For local runs only, `compose.yaml` in the repo root adds a one-shot `setup` service (`scripts/docker_setup.py`) that fills a local Model Hub before the Inference Server starts, so `docker compose up -d` needs nothing but Docker. It is our side's preparation, not a second container on the customer's server: there, only the Inference Server runs (ADR 0004).

## Why it's built this way

| Decision | Why |
|---|---|
| **Download in the server's own container, before serving** | One image, one command for the customer. A failed download exits with code 4; Docker's restart policy retries and the download resumes. An init container was considered and rejected for one server ([ADR 0004](adr/0004-download-in-container-only-from-model-hub.md)). |
| **Only the Model Hub, no redirects, https** | The firewall allows one domain. A redirect could lead to Blob Storage or a CDN (blocked) and would send the Customer Token to another host. Plain http only with `INFERENCE_HUB_ALLOW_HTTP=true` for local runs. |
| **Partial folder + one rename** | A half-downloaded Model Version can never be served; the startup size check (ADR 0003) stays as a second line of defence. |
| **sha256 of every file, at download** | Required by ADR 0003. A resumed file is hashed in full (bytes already on disk + new bytes). A mismatch discards the file and retries; it never reaches the model folder. |
| **Manifest checked before any download** | The same rules as at startup (safe paths, `ALLOWED_SUFFIXES`, safetensors weights, each path once and no entry named `manifest.json`, letter case ignored). A bad Manifest can't make the client write outside the volume, fetch pickle files or overwrite the Manifest. |
| **Resume with HTTP Range, retry with backoff** | 1.6 to 12 GB over a customer's link will be interrupted sometimes. 5 attempts per request (1, 2, 4, 8 s), then exit 4; the restart continues from the bytes already on disk. |
| **Two exit codes: 4 retry, 5 needs a person** | Docker's restart policy can't tell exit codes apart, so both restart (Docker waits up to a minute between restarts). For a wrong token or an unknown Model Version that costs one small request per restart, and the container recovers by itself once the cause is fixed. The code tells monitoring whether to wait or to call someone. |
| **sha256 mismatch: one retry, then a marker** | Over TLS a mismatch is almost never a transmission error. A second mismatch means the Model Hub's file is wrong, so the server writes `.<version>.sha256-failed` and later starts stop without downloading, instead of re-downloading up to 12 GB on every restart. |
| **Volume folder per Model Version** (`/models/<name>/<version>`) | Model Versions never change, so the folder is a safe cache key. It also makes updates without downtime possible: a new version downloads next to the running one. |
| **`docker stop` ends a download at once** | compose runs a tiny init as PID 1 (`init: true`), and the server handles SIGTERM itself. Without that, PID 1 ignores SIGTERM and Docker kills it after 10 s. The partial files stay, and the next start resumes. |
| **Lock file** | Several containers sharing one volume ([overview.md](overview.md#several-containers-on-one-on-prem-server)) don't download the same model twice; the second waits, then uses the result. |
| **Disk space checked before downloading** | Fails at once with "need X GB, Y GB free" instead of after hours. |
| **Existing broken model folder is reported, not deleted** | It wasn't made by the download step (those appear only complete), so it may be someone's manual copy. |
| **Customer Token as a Docker secret** (`INFERENCE_HUB_TOKEN_FILE`) | Not visible in `docker inspect` or the environment; never logged. |
| **Configurable start period** (`INFERENCE_START_PERIOD`, default 30m) | `/ready` is 503 for the whole first download; a 12 GB model over 50 Mbit/s takes about 32 min. The installer sets the start period per site without rebuilding the image. |
| **Hardened container** | Non-root (uid 10001), read-only root filesystem, all capabilities dropped, `no-new-privileges`; only `/models` and a `/tmp` tmpfs are writable. |
| **Manifest rules stay copied, guarded by a drift test** | Only the Inference Server downloads, so a shared package wasn't worth a third project. `tests/test_hub_rules.py` compares both rule sets (file types, names, paths, sha256 format, and the file-list rule on the same sample Manifests), and the Inference Server's CI also runs when the hub's rule files change ([ADR 0003](adr/0003-size-check-at-startup-checksums-at-download.md), updated). |

## How to run it

```bash
cd inference
mkdir -p secrets && printf '%s' "<Customer Token>" > secrets/hub_token
export INFERENCE_API_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
INFERENCE_HUB_URL=https://models.example.com docker compose up -d
```

Settings and the local setup against `../hub`: [inference/README.md](../inference/README.md#docker).

## Proof that it works

### End to end, with the real 1.6 GB Model Version

`inference/scripts/e2e_download.sh hub/data/models/bart-large-mnli/v1` on a MacBook (Docker 29.9.3). It publishes the model into a throwaway Model Hub, builds both images, and runs the Inference Server with an empty volume:

```text
== 1. The image holds no model
PASS  safetensors files in the image                 0
      image size: 1.64GB, model: 1,5G

== 2. First start, empty volume: download, check, serve
PASS  /ready after the download                      200
      empty volume to ready: 38 s
PASS  log: download started                          yes
PASS  log: every sha256 matches                      yes
PASS  log: model loaded                              yes
PASS  sha256 of the weights on the volume            cfbb687dbbd9df99fe865e1860350a22aebac4d26ee4bcb50217f1df606a018e
PASS  no partial folder left                         no
PASS  hub served 6 files                             6
PASS  classify: best label                           finance
      {"model":"bart-large-mnli","version":"v1","results":[{"labels":[{"label":"finance","score":0.9101991057395935},{"label":"technology","score":0.07320971041917801},{"label":"sports","score":0.01659122109413147}]}]}

== 3. Restart: model already on the volume, nothing downloaded
PASS  /ready after restart                           200
      restart to ready: 5 s
PASS  log: nothing to download                       yes
PASS  hub downloads during restart                   6

== 4. Container stopped mid-download (docker stop): stops at once, the next start resumes
      stopped with 146800640 bytes of model.safetensors on the volume, docker stop took 0.7 s
PASS  docker stop under 5 s (not the 10 s kill timeout) yes
PASS  exit code after SIGTERM                        143
PASS  log: stop explained                            yes
PASS  /ready after resumed download                  200
PASS  log: resumed, not restarted                    yes
PASS  log: resumed file checked                      yes
      hub log of the resumed request: file=model.safetensors bytes=258998272-1629437146/1629437147

== 5. Wrong Customer Token: clear error, nothing written
PASS  wrong token refused                            yes
PASS  exit code 5 (needs a person)                   yes

== 6. Tampered file on the hub: refused after one retry, never put in place, not re-downloaded
PASS  tampered file refused                          yes
PASS  exit code 5 (needs a person)                   yes
PASS  next start: refused without downloading        yes
PASS  next start: exit code 5                        yes
PASS  model folder not created                       yes

== 7. Container hardening and secrets
PASS  runs as non-root user                          inference
PASS  read-only root filesystem                      true
PASS  all capabilities dropped                       [ALL]
PASS  Customer Token not in environment              0
PASS  Customer Token not in logs                     0
PASS  API Key not in logs                            0
PASS  log line: UTC timestamp + request id           yes
PASS  X-Request-ID echoed                            case-4411
PASS  docker health status                           healthy

ALL CHECKS PASSED
```

The sha256 in step 2 is the one in the Model Hub's Manifest for `model.safetensors`. In step 4 the container was stopped with `docker stop` while about 146 MB were on disk. It stopped in 0.7 s with exit code 143, not after Docker's 10 s kill timeout, and logged why. More bytes reached the disk before the stop took effect, and the next start asked the hub only for the rest (`bytes=258998272-`). Step 7 checks the log format (UTC timestamp, request id, Model Version in the classify line) and that `X-Request-ID` is echoed.

### Tests and scans

```text
182 passed, 100% line and branch coverage (Python 3.13)
src/inference_server/download.py       242      0     60      0   100%
pip-audit:  No known vulnerabilities found
Trivy (image, HIGH/CRITICAL, fixable):  0  (Debian 13.8)
Drift test, hub allowlist changed to include ".bin":  FAILED test_allowed_file_types_match_the_hub
```

The download tests run against a mocked Model Hub (network stays blocked in tests). They cover resume, a hub that ignores Range, lost connections, 5xx and 429 with backoff, giving up (exit 4), wrong sha256 (one retry, then the marker stops later starts; exit 5), oversized files, redirects, 401/403/404, bad Manifests (pickle file, `../` path, no weights, wrong version, a path listed twice, an entry named `manifest.json`), an empty Customer Token, a full disk, a broken existing folder, two processes sharing one volume, and the Customer Token never appearing in logs or errors.

## Limits and next steps

- **Updates need a restart** with a new `INFERENCE_MODEL_VERSION`. The old model is down from the restart until the new one is ready (download plus load). Updates without downtime remove this gap for servers that follow the Assigned Version ([zero-downtime-updates.md](zero-downtime-updates.md)); with a pinned version it remains.
- **Old Model Versions stay on the volume** until removed by hand when the version is pinned. Servers following the Assigned Version keep only the current and the previous one ([zero-downtime-updates.md](zero-downtime-updates.md)).
- **Image size:** 1.64 GB, almost all CPU torch and transformers. It changes only with software updates, not model updates. A slimmer runtime (e.g. ONNX) is a possible next step ([overview.md](overview.md#limits-and-next-steps)).
- **Start period:** the healthcheck ignores failures for 30 minutes by default, to cover the first download. Set `INFERENCE_START_PERIOD` in compose to *model size ÷ link speed, plus a margin* (12 GB at 50 Mbit/s ≈ 32 min → `45m`). Otherwise a slow first download shows as *unhealthy*, and an orchestrator would restart it in the middle of the download.
- **`fetch` needs the API Key** although it doesn't use it, because both commands share the settings. Harmless (the container needs the key anyway), but could be split later.
- **Base images are pinned by tag** (`python:3.12-slim`, `uv:0.11`), as in the hub's image. Pinning by digest is stricter but needs a bot to keep the security updates flowing.
- **A proxy at the customer** is honoured through `HTTPS_PROXY`, as the HTTP client reads the standard proxy variables.
