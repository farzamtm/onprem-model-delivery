---
status: accepted
---

# The Inference Server container downloads its Model Version itself, only from the Model Hub, before it serves

The Docker image holds no model. When the container starts, `inference-server serve --fetch` checks the `/models` volume for the configured Model Version and, only if it's missing, downloads it from the Model Hub, checks every sha256, and then starts serving. The download step is the only code in the Inference Server that goes online, and it talks only to the configured Model Hub URL: it follows no redirects, requires `https` (plain http only with an explicit local opt-in), and never logs the Customer Token. Serving stays offline as before (`HF_HUB_OFFLINE`, `local_files_only`).

Files are downloaded into a hidden partial folder next to the model folder and renamed into place in one step after every checksum matches, so `/models/<name>/<version>` exists only when it's complete. A lock file stops two containers sharing the volume from downloading at the same time.

## Why

- **One image, one process, one command.** The customer runs one container; there is no second container or job to order and monitor. Docker's restart policy already covers a failed download: the process exits with code 4, restarts, and resumes where it stopped.
- **The firewall allows one domain.** A redirect could point to Blob Storage or a CDN, which the customer's firewall blocks, and would send the Customer Token to another host. Refusing redirects makes the rule from ADR 0001 hold on the client side too.
- **A half-downloaded model must never be served.** Renaming one folder is atomic on the same filesystem, so a crash, a full disk or a killed container leaves the model folder absent (and the partial folder to resume from), never half-filled. The startup size check (ADR 0003) remains as a second line of defence for folders copied by hand.
- **The Manifest is checked before any download.** It goes through the same rules as at startup (names, safe paths, `ALLOWED_SUFFIXES`, safetensors weights), so a bad Manifest can't make the client write outside the volume or fetch pickle files.

## Considered options

- **Separate init container or sidecar** (a downloader image that fills the volume, then the server starts): keeps all network code out of the serving image, but needs two images, an ordering contract (`depends_on: service_completed_successfully`) and two things to update. Rejected for one customer server; worth revisiting on Kubernetes, where init containers are native.
- **Download in the background while the server is already up:** the server would answer `/ready` 503 until the download ends. Same result for a first start, more moving parts. It is the right shape for updates without downtime (ADR 0006), not for the first download.
- **Follow redirects to a CDN for speed:** breaks the one-domain rule (ADR 0001).
- **Stop the container for good on errors that need a person:** Docker's restart policies can't tell exit codes apart, and `on-failure:N` would also give up on a long network outage. Instead, both kinds restart (Docker waits up to a minute in between): exit code 4 means "worth retrying", 5 means "needs a person". Only the expensive case, a file failing its sha256 check twice, is stopped from repeating, by a marker file on the volume.
- **Overwrite or delete a broken model folder automatically:** a model folder that exists but is incomplete wasn't made by the download step. It may be someone's manual copy, so the server reports it and stops instead of deleting it.

## Consequences

- The serving image contains an HTTP client (`httpx2`, already a dependency of the Hugging Face libraries). The rule "the Inference Server never goes online" in `CLAUDE.md` became "the Inference Server talks only to the Model Hub, and only to download".
- The volume must be writable by the container user (uid 10001); the root filesystem stays read-only.
- The first start takes as long as the download (37–46 s for 1.6 GB on a local network, measured in four end-to-end runs of the download on first start). The healthcheck ignores failures for 30 minutes by default. A slower link or a larger model needs a longer start period, set per site with `INFERENCE_START_PERIOD` in compose (model size ÷ link speed, plus a margin).
- Model Versions never change once published, so the folder `/models/<name>/<version>` is a safe cache key: a present, size-checked folder is never downloaded again.
