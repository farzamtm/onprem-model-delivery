---
status: accepted
---

# The Inference Server switches to a new Model Version inside the running process

When the Assigned Version changes (ADR 0005), the Inference Server downloads the new Model Version into its own folder next to the running one, loads it in a background thread while the old one keeps answering, and then swaps which loaded model new requests use. That's one assignment in memory, so it takes no time. Requests already running finish on the old model, and every answer names the Model Version that computed it. The served version is recorded in a pointer file on the volume (`/models/<name>/.current`), written before the switch, so a restart serves it again without contacting the Model Hub. A volume without a pointer file but with complete Model Versions (a server upgraded from a setup with a pinned version) starts offline on the newest of them, and the updater takes over from there. After a switch, versions other than the new and the replaced one are deleted.

A server follows the Assigned Version only when no version is pinned: `INFERENCE_MODEL_VERSION` and `INFERENCE_MODEL_DIR` both unset. Pinned servers behave as before: they download their version on first start and never change it.

## Why

- **One container, nothing extra for the customer to run.** The customer starts the same single container as with a pinned version (ADR 0004). There's no proxy, second container or orchestrator to install, configure and monitor on their server.
- **No downtime and no lost requests.** The old model answers until the new one is ready. The swap happens between requests, and a request keeps the model it started with. `/ready` stays 200 throughout, so Docker's healthcheck and the customer's monitoring see no gap.
- **Failures stay harmless.** A refused download, a broken file or a model that fails to load leaves the old version serving, and the reason is logged. The download step is the one used on first start, so the same rules hold: one domain, no redirects, every sha256 checked before the folder appears.
- **Rollback is a load, not a download.** The replaced version stays on the volume, so assigning it again only loads it.

## Considered options

- **Blue-green with two containers and a reverse proxy** (start a second container on the new version, switch the proxy, stop the old one): also handles new *software*, not just new models, and isolates the two models in separate processes. But the customer would run a proxy and a coordinator, and something on their side has to decide when to switch. That's worth it on Kubernetes (two Deployments, or a rolling update with a readiness probe), not for one Docker host.
- **Download in the background, then restart the container on the new version:** simple, and memory never holds two models. But the restart is downtime: loading takes 5–7 s for 1.6 GB and minutes for 12 GB. Reducing downtime is the point of the task.
- **Reload the model into the same slot, refusing requests (503) while loading:** needs no extra memory, but it's still downtime, only shorter.
- **A symlink `current → v2` on the volume:** the classic way to switch atomically on disk. We keep a small JSON pointer file instead, replaced with an atomic rename. Symlinks behave differently on some volume drivers and on Windows hosts, and a JSON file can take more fields later.

## Consequences

- **Memory: twice the model during a switch.** Both models are loaded until the old one's last request ends. For a 12 GB model the container needs about 24 GB at that moment. If loading runs out of memory and the process is killed, the restarted server serves the old version again (the pointer file is only written once the new version is loaded). A marker file `.<version>.load-failed` stops it from trying that version again in a loop; a person deletes it after raising the memory limit.
- **Requests slow down while the new model loads**, because both share the CPU. Requests aren't refused because of this.
- **Only Model Versions update this way.** New Inference Server *software* still ships as a new image and a container restart with a short downtime. That restart stays short: the model is on the volume, so nothing is downloaded again.
- **Disk: up to three versions at once** (previous, current, and the one downloading). Older versions are deleted after a switch, but only folders that hold a valid Manifest of that model and version, so files copied there by hand are never touched. Servers that share a volume but pin other versions should set `INFERENCE_DELETE_OLD_VERSIONS=false`.
- **The updater is a second piece of online code** next to the download step: one small `GET …/assigned` per interval, to the configured Model Hub only, with the same client (no redirects, https, Customer Token never logged).
