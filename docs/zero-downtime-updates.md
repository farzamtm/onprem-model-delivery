# Updates without downtime, and a language model

**Purpose:** updates cause no downtime: the old Model Version keeps running while the new one downloads in the background. And the Inference Server can serve a more interesting model than a classifier: a language model.

**Result:** an Inference Server without a pinned version follows the **Assigned Version** we set for the customer on the Model Hub (`model-hub assign`, [ADR 0005](adr/0005-model-hub-assigns-model-versions.md)). It asks the Model Hub every few minutes. When the answer changes, it downloads the new Model Version next to the running one, loads it while the old one keeps answering, and switches in one step ([ADR 0006](adr/0006-inference-server-switches-model-versions-in-process.md)). Requests sent during the switch all succeed. Rolling back is assigning the previous version again; it's still on the volume, so it's only loaded.

**Language model:** a Model Version can also be a causal language model (Qwen2.5-0.5B-Instruct as the example). Then the server answers `POST /v1/model/generative` with chat answers instead of `/v1/model/classifier`, and it is delivered and updated the same way ([ADR 0007](adr/0007-language-model-as-model-version.md), [below](#language-model)).

## How it works

```
we (Model Hub CLI)                Model Hub                          Inference Server (customer)
model-hub assign --version v2 ──► assignments.json
                                                   ◄── GET /v1/models/<m>/assigned   every 300 s
                                  {"version": "v2"} ──►  v2 ≠ v1 (served):
                                                   ◄── GET …/v2/manifest, …/v2/files/*  (sha256 checked,
                                                                                         /models/<m>/v2)
                                                         load v2 in a background thread  ─┐ v1 keeps
                                                         write /models/<m>/.current {v2} ─┤ answering
                                                         switch: new requests → v2       ─┘
                                                         delete versions other than v2 and v1
```

### Files

```
inference/
├── src/inference_server/
│   ├── updater.py        new: startup choice (pointer file, version on the volume, or Assigned Version),
│   │                     the Updater thread, switch, load-failed marker, deleting old versions
│   ├── download.py       asks for the Assigned Version; downloads any version into any folder
│   ├── model.py          ActiveModel (the slot requests use, swapped in one step); ModelSlot.load()
│   ├── api.py            starts and stops the Updater; requests take the slot from ActiveModel
│   ├── cli.py            serve/fetch resolve the Assigned Version when no version is pinned
│   └── config.py         INFERENCE_UPDATE_INTERVAL_SECONDS, INFERENCE_DELETE_OLD_VERSIONS
├── compose.yaml          INFERENCE_MODEL_VERSION empty by default: follow the Assigned Version
├── scripts/e2e_updates.sh the end-to-end proof below
└── tests/test_updater.py startup, switch, rollback, cleanup and every failure path
docs/adr/0006-inference-server-switches-model-versions-in-process.md
```

## Why it's built this way

| Decision | Why |
|---|---|
| **Switch inside the running process** | One container for the customer, as with a pinned version. No proxy or second container to run. `/ready` stays 200 the whole time. Blue-green with a proxy was considered and fits Kubernetes better ([ADR 0006](adr/0006-inference-server-switches-model-versions-in-process.md)). |
| **The server asks, the hub answers** | The customer's firewall only lets connections out. Polling needs no open port and no new secret: the read-only Customer Token is enough ([ADR 0005](adr/0005-model-hub-assigns-model-versions.md)). |
| **Same download step as on first start** | One domain, no redirects, https, every sha256 checked, partial folder renamed into place. A new version can't be served half-downloaded. |
| **A request keeps the slot it started with** | Its answer names the Model Version that computed it, even if a switch happens in between. The old model is freed once its last request ends. |
| **Pointer file `.current` on the volume** | A restart serves the same version offline and fast; the updater then checks at once. Written (atomic rename) after the new version is loaded and before the switch, so it never names a version that isn't served. |
| **Upgrading a server with a pinned version needs no network** | No pointer file yet, but complete Model Versions on the volume: the server starts on the newest of them and the updater takes over. Hub unreachable or nothing assigned yet doesn't stop the server. |
| **Keep the replaced version, delete older ones** | Rollback without a download; disk holds at most three versions (replaced, current, downloading). Only folders with a valid Manifest of that model and version are deleted. |
| **Failures keep the old version serving** | Hub unreachable: retried next check. Download cut off: resumes next check. Refused download or failed load: logged as an error, version skipped until restart. |
| **`.<version>.load-failed` marker** | Loading needs memory for two models. If that gets the process killed, Docker restarts it on the old version, and the marker stops a crash loop. A clean `docker stop` during loading removes it, and a stopping server never switches. |
| **Pinning stays possible** | `INFERENCE_MODEL_VERSION` or `INFERENCE_MODEL_DIR` set: no polling, no switching; a Model Version changes only with a restart ([docker-model-download.md](docker-model-download.md)). |

## Trade-offs to know

- **Memory: twice the model during a switch.** A 12 GB model needs about 24 GB for the switch.
- **Requests get slower while the new model loads** (shared CPU), but none are refused.
- **Only Model Versions update without downtime.** New Inference Server software is a new image and a short restart; the model isn't downloaded again.
- **Several servers on one volume** download once (lock file) but load each on their own. If some pin other versions, set `INFERENCE_DELETE_OLD_VERSIONS=false`.
- **An assignment reaches every server of the customer at their next check.** A version that fails to load is never switched to, but one that loads and classifies worse would be. Before `model-hub assign`, we measure a classifier with `inference-server evaluate` on our side: it compares the new and the running Model Version on a labelled dataset and exits with code 6 if the new one gets fewer right ([ADR 0009](adr/0009-evaluate-before-assign-on-our-side.md), usage in [`inference/README.md`](../inference/README.md)). `assign` itself checks nothing, and staged rollouts (one server first) aren't built.

## Proof that it works

### End to end, with the real 1.6 GB Model Version

`inference/scripts/e2e_updates.sh hub/data/models/bart-large-mnli/v1` on a MacBook (Docker 29.10.1, 8 GB for Docker). It publishes the model three times (v1, v2, v3, same weights) plus a broken v4 (valid Manifest, weights that can't be loaded) into a throwaway Model Hub. Then it starts the Inference Server with nothing pinned and checks every 3 s (`INFERENCE_UPDATE_INTERVAL_SECONDS=3`). In steps 2, 4 and 6 a client sends classify requests one after another, without pause, during the whole switch. On CPU each takes about a second, so each switch saw 9–12 requests.

```text
== 0. A throwaway Model Hub with bart-large-mnli v1, v2, v3 (same weights) and a broken v4
assigned bart-large-mnli v1 to acme (was: none)
PASS  Customer Token written for the Docker secret   1

== 1. First start, nothing pinned: downloads the Assigned Version (v1)
PASS  /ready                                         200
PASS  serves the Assigned Version                    v1
PASS  log: asked the hub, first start                yes
PASS  pointer file                                   {"version": "v1"}

== 1b. Upgrade from a pinned setup: no pointer file, nothing assigned, Model Hub stopped
unassigned bart-large-mnli v1 from acme
PASS  starts offline on the version on the volume    v1
PASS  log: adopted the version on the volume         yes
PASS  pointer file written                           {"version": "v1"}

== 2. Assign v2 while requests keep coming: downloaded and switched without downtime
assigned bart-large-mnli v2 to acme (was: v1)
      assigned to serving v2: 7 s
PASS  serves v2                                      v2
PASS  failed requests during the switch              0
      answers (count×status/version): 8×200/v1 4×200/v2
PASS  answered by v1, then by v2                     v1 v2
PASS  log: change noticed                            yes
PASS  log: every sha256 of v2 matches                yes
PASS  log: switched                                  yes
PASS  pointer file                                   {"version": "v2"}
PASS  on the volume (v1 kept for rollback)           v1 v2
      2026-12-02T17:55:46.175Z INFO inference_server request_id=- downloading model=bart-large-mnli/v1 files=6 bytes=1632149330 from http://model-hub:8080
      2026-12-02T17:55:50.409Z INFO inference_server request_id=- model=bart-large-mnli/v1 downloaded, every sha256 matches, seconds=4.2
      2026-12-02T17:55:50.515Z INFO inference_server request_id=- loading model=bart-large-mnli/v1 from /models/bart-large-mnli/v1
      2026-12-02T17:55:51.277Z INFO inference_server request_id=- model ready model=bart-large-mnli/v1 seconds=0.8
      2026-12-02T17:55:59.935Z INFO inference_server request_id=- loading model=bart-large-mnli/v1 from /models/bart-large-mnli/v1
      2026-12-02T17:56:00.294Z INFO inference_server request_id=- model ready model=bart-large-mnli/v1 seconds=0.4
      2026-12-02T17:56:06.980Z INFO inference_server request_id=- Assigned Version changed model=bart-large-mnli from=v1 to=v2, updating in the background
      2026-12-02T17:56:06.988Z INFO inference_server request_id=- downloading model=bart-large-mnli/v2 files=6 bytes=1632149330 from http://model-hub:8080
      2026-12-02T17:56:10.925Z INFO inference_server request_id=- model=bart-large-mnli/v2 downloaded, every sha256 matches, seconds=3.9
      2026-12-02T17:56:10.928Z INFO inference_server request_id=- loading model=bart-large-mnli/v2 from /models/bart-large-mnli/v2
      2026-12-02T17:56:11.258Z INFO inference_server request_id=- model ready model=bart-large-mnli/v2 seconds=0.3
      2026-12-02T17:56:11.259Z INFO inference_server request_id=- switched model=bart-large-mnli from=v1 to=v2 seconds=4.3

== 3. Restart: serves v2 from the volume, nothing downloaded
PASS  serves v2 after restart                        v2
PASS  log: no network needed at startup              yes
PASS  hub downloads during restart                   12

== 4. Roll back to v1 under load: still on the volume, so only loaded
assigned bart-large-mnli v1 to acme (was: v2)
      assigned to serving v1: 1 s
PASS  serves v1                                      v1
PASS  failed requests during the rollback            0
      answers (count×status/version): 4×200/v1 5×200/v2
PASS  answered by v2, then by v1                     v2 v1
PASS  hub downloads during the rollback              12
PASS  pointer file                                   {"version": "v1"}

== 5. Assign v3: downloaded and switched; v2 (neither served nor replaced) deleted
assigned bart-large-mnli v3 to acme (was: v1)
PASS  serves v3                                      v3
PASS  log: old version deleted                       yes
PASS  on the volume                                  v1 v3

== 6. Assign the broken v4 under load: loading fails, v3 keeps serving, no restart loop
assigned bart-large-mnli v4 to acme (was: v3)
PASS  still serves v3                                v3
PASS  failed requests                                0
PASS  container restarts                             0
PASS  log: not switching, still serving              yes

== 7. Secrets
PASS  Customer Token not in logs                     0
PASS  API Key not in logs                            0
PASS  only the Model Hub was contacted               0
        3 http://0.0.0.0:8000
        4 http://model-hub:8080

ALL CHECKS PASSED
```

- **Step 1b:** this is an upgrade from a server with a pinned version. The pointer file was removed, the assignment cleared and the Model Hub stopped. The server still started offline on the v1 already on the volume.
- **Step 2:** the assignment changed at 17:56:06. The server downloaded v2 (3.9 s), loaded it (0.3 s) and switched at 17:56:11. All twelve requests got 200: eight answered by v1, then four by v2.
- **Step 3:** the hub's download count stayed at 12 (v1 and v2, six files each).
- **Step 4:** rolling back took 1 s, with no download. All nine requests got 200.
- **Step 6:** the broken v4 failed to load. v3 kept answering, and the container didn't restart.
- **Step 7:** the three `http://0.0.0.0:8000` lines are uvicorn's own listening address, one per container start.

### Tests

```text
249 passed, 100% line and branch coverage (Python 3.13); was 206 before this change
src/inference_server/updater.py        168      0     40      0   100%
src/inference_server/download.py       292      0     66      0   100%
src/inference_server/model.py           84      0      8      0   100%
```

## Language model

```
POST /v1/model/generative  {"messages": [{"role": "user", "content": "…"}], "max_new_tokens": 64}
  → {"text": "…", "finish_reason": "stop", "usage": {"prompt_tokens": 43, "completion_tokens": 19}}

load_engine(model folder)            reads config.json "architectures"
  …ForCausalLM               → TextGenerator       → /v1/model/generative  (/v1/model/classifier answers 409)
  …ForSequenceClassification → ZeroShotClassifier  → /v1/model/classifier  (/v1/model/generative answers 409)
  anything else              → fails to load (no code from the model is ever run)
```

### Files

```
inference/src/inference_server/
├── generator.py   new: TextGenerator (chat template, greedy or sampled decoding, finish_reason)
├── engines.py     new: load_engine() picks the engine from config.json; ENDPOINTS
├── model.py       ModelSlot.use(timeout, task) refuses a request for the other task (WrongTaskError)
├── api.py         POST /v1/model/generative, 409 for the wrong endpoint, `task` in /ready and /v1/model
└── config.py      INFERENCE_MAX_MESSAGES, INFERENCE_MAX_MESSAGE_CHARS, INFERENCE_MAX_NEW_TOKENS
inference/scripts/e2e_generate.sh   the end-to-end proof below
docs/adr/0007-language-model-as-model-version.md
```

### Why it's built this way

| Decision | Why |
|---|---|
| **A language model is just another Model Version** | Publish, assign, download, sha256 checks and the zero-downtime switch work unchanged; the Model Hub and the Manifest format don't change. |
| **The model's `config.json` decides the endpoint** | It's in every model folder and can't disagree with the weights; no new Manifest field. |
| **Qwen2.5-0.5B-Instruct** | Apache-2.0, 988 MB of safetensors, built into transformers (no `trust_remote_code`), usable on CPU, and two copies fit in memory during a switch. |
| **bfloat16, the model's own dtype** | Measured in the container: 4.9 tokens/s vs 2.8 in float32, at half the memory. |
| **Greedy by default** | The same request gives the same answer; sampling is opt-in with `temperature`. |
| **Limits** | Messages, characters per message and `max_new_tokens` are capped, so one request can't hold the model for minutes. A chat too long for the model's context gets 422. |
| **The updater keeps the kind** | A new version of another kind (language model replacing a classifier) isn't switched to: callers use the other endpoint. That's a new model name, not an update. |

Trade-offs: CPU generation is slow (4–5 s for a 20-token answer in Docker on a MacBook), one request at a time, and there's no streaming. For more throughput the next step is a GPU image or a dedicated LLM server (ADR 0007).

### Proof

(Run before the endpoints were renamed in inference-server 0.6.0, so the output below still says `/v1/generate` and `/v1/classify`; they are now `/v1/model/generative` and `/v1/model/classifier`.)

`inference/scripts/e2e_generate.sh /tmp/qwen2.5-0.5b-instruct` (the download in `hub/README.md`), Docker 29.10.1. Requests are sent back to back for 12 s before and after the assignment of v2:

```text
== 0. A throwaway Model Hub with qwen2.5-0.5b-instruct v1 and v2 (same weights)
assigned qwen2.5-0.5b-instruct v1 to acme (was: none)
      published: config.json generation_config.json merges.txt model.safetensors README.md tokenizer_config.json tokenizer.json vocab.json (953M)

== 1. First start: downloads the language model, loads it offline
PASS  /ready                                         200
      empty volume to ready: 39 s
PASS  task                                           generate
PASS  log: every sha256 matches                      yes

== 2. /v1/generate answers; /v1/classify is refused
      {"model":"qwen2.5-0.5b-instruct","version":"v1","text":"Please pay our invoice #4411 by the end of the next business day.","finish_reason":"stop","usage":{"prompt_tokens":43,"completion_tokens":19}}
PASS  finish_reason                                  stop
PASS  answer mentions the invoice                    yes
PASS  same request, same answer (greedy)             Please pay our invoice #4411 by the end of the next business day.
PASS  classify on a language model                   409
      log: generated model=qwen2.5-0.5b-instruct version=v1 messages=2 prompt_tokens=43 completion_tokens=19 finish_reason=stop ms=4844
PASS  request or answer texts in logs                0

== 3. Assign v2 while generate requests keep coming: switched without downtime
assigned qwen2.5-0.5b-instruct v2 to acme (was: v1)
      assigned to serving v2: 10 s
PASS  serves v2                                      v2
PASS  failed requests during the switch              0
      answers (count×status/version): 4×200/v1 2×200/v2
PASS  answered by v1, then by v2                     v1 v2
      2026-12-02T21:20:16.203Z INFO inference_server request_id=- model=qwen2.5-0.5b-instruct/v1 downloaded, every sha256 matches, seconds=2.6
      2026-12-02T21:20:16.862Z INFO inference_server request_id=- model ready model=qwen2.5-0.5b-instruct/v1 seconds=0.6
      2026-12-02T21:20:44.370Z INFO inference_server request_id=- Assigned Version changed model=qwen2.5-0.5b-instruct from=v1 to=v2, updating in the background
      2026-12-02T21:20:50.804Z INFO inference_server request_id=- model=qwen2.5-0.5b-instruct/v2 downloaded, every sha256 matches, seconds=6.4
      2026-12-02T21:20:51.694Z INFO inference_server request_id=- model ready model=qwen2.5-0.5b-instruct/v2 seconds=0.9
      2026-12-02T21:20:51.694Z INFO inference_server request_id=- switched model=qwen2.5-0.5b-instruct from=v1 to=v2 seconds=7.3

== 4. Secrets
PASS  Customer Token not in logs                     0
PASS  API Key not in logs                            0

ALL CHECKS PASSED
```

- **Step 2:** the answer is correct and ends on its own (`stop`). Repeating the request gave the same text. `/v1/classify` on the language model answered 409. The log has only counts.
- **Step 3:** all six requests sent during the switch got 200 (four from v1, then two from v2). Each answer takes about 4.8 s, so the sample is small.

Tests: 285 passed, 100% line and branch coverage. `test_generator.py` runs the real generation code on a tiny random Qwen2 model built locally (with a byte-level BPE tokenizer and a chat template), so no test downloads anything.

