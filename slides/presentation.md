---
marp: true
lang: en
title: Model updates on customer servers
paginate: true
size: 16:9
style: |
  section { font-size: 32px; padding: 52px 72px; line-height: 1.35; color: #172637; background: #fff; }
  h1 { font-size: 62px; color: #1f4e79; }
  h2 { font-size: 48px; color: #1f4e79; margin-bottom: 0.45em; }
  li { margin-bottom: 0.25em; }
  table { font-size: 27px; }
  pre { font-size: 21px; line-height: 1.3; }
  .small { font-size: 22px; color: #40546a; }
---

<!-- _paginate: false -->

# Model updates on customer servers

Ship models separately and switch them while the service keeps running

<span class="small">Portfolio project · built and tested locally</span>

<!--
Opening: I'll show what happens on the customer's server on first start, how I roll out a new
Model Version, and what is still missing before production use. Then the design trade-offs
and, if there is time, a short demo.
-->

---

## Why the model has to leave the image

- The model is **0.5 to 12 GB** and runs on the customer's server.
- The firewall allows the Docker registry and **one vendor domain**.
- In the old image the model is baked in. Every software update makes the customer download it again. During the restart the service is offline for a while.

<!--
Goal: ship software and model separately. While the model changes, the running service should
keep answering requests. Inputs stay with the customer.
-->

---

## The setup

```
 our side                                     customer side
┌──────────────────────────────┐             ┌──────────────────────────────────┐
│ Model Hub  models.vendor.com │   HTTPS,    │ Inference Server (image without  │
│ • one token per customer     │   outbound  │ model)                           │
│ • Manifest with SHA-256      │   only      │ • downloads Model Version once   │
│ • serves files itself        │ ◄────────── │ • asks for new versions          │
│ • assigns versions           │             │ • answers requests offline       │
└──────────────────────────────┘             └──────────────────────────────────┘
                                               ▲ Docker registry: software only
```

The customer's server asks, the hub answers. No port is open on the customer's side.

<!--
Model Hub, Inference Server and the Docker image without the model. Both services use FastAPI.
Because the hub serves the files itself and never redirects to Blob Storage, every download
stays on the allowed domain. The model files live on a Docker volume. The customer's
applications call the Inference Server locally with an API Key.
-->

---

## The flow from start to finish

```
 ML team                   Model Hub                   Inference Server at the customer
 ───────                   ─────────                   ────────────────────────────────
 1  publish v1 ──────────► Manifest with SHA-256
 2  token add ───────────► Customer Token ···········► stored as a Docker secret
 3  assign v1 ───────────► customer acme: v1
                                                       4  docker compose up
                           Manifest, files ◄────────── 5  v1 missing: download, check SHA-256
                                                       6  ready, answers requests offline
 7  publish v2 ──────────► Manifest with SHA-256
 8  evaluate: v2 against v1 on the test dataset, on our side
 9  assign v2 ───────────► customer acme: v2
                           "v2" ◄───────────────────── 10 every 5 min: which version?
                           files ◄──────────────────── 11 download v2 in background, v1 answers
                                                       12 switch, keep v1 for rollback
```

<span class="small">The customer's server opens the arrows from the right, outbound over HTTPS. Dotted: one-time handover of the token.</span>

<!--
Walk through the slide once from top to bottom; the next slides go into the individual steps.
1–3 happen on our side: publish the model folder, create a token for the customer, assign a
version. The token is shown once and handed over through a secure channel.
4–6 are the Docker image without the model: the image holds no model, on first start the
server downloads the Assigned Version, checks every file and is then independent of the hub.
7–12 are the zero-downtime updates: publish a new version, measure it against the running one
on our side, assign it. The server notices on its next check, downloads in the background and
switches.
Rollback is step 9 with v1, with no download and no new measurement.
The hub never connects to the customer.
-->

---

## How the Model Hub secures downloads

- Each customer gets their own Customer Token for the models they are allowed. The token can be revoked on its own.
- Each published Model Version has a Manifest with file sizes and SHA-256 checksums. It never changes again.
- The hub logs downloads. After an interruption, the server resumes the download.

<!--
Model Hub. The hub stores tokens only as a hash and compares them in constant time.
Only safetensors, JSON and text, no pickle files, because those can run code when loaded.
37 of 37 end-to-end checks passed, including access control, checksums, resuming after an
interruption at 500 MB and immediate token revocation. Details in docs/model-hub.md.

Question: How does the token get to the customer, and what if it leaks?
model-hub token add creates it and shows it exactly once. Handover through a secure channel;
on the customer's side it is a Docker secret and never appears in a log. If it leaks:
token revoke takes effect immediately without restarting the hub, then issue a new token. The
running Inference Server keeps answering with its model on the volume; only updates wait until
the new token is in place. Today it's one token per customer; one per server would be better.

Question: Is the token safe on the customer's side? Shouldn't it be hashed there?
No, that doesn't work: the server has to send the token. A hash would simply be the new
password; whoever steals the file sends the hash. Hashing only happens on the checking side,
at the hub. On the customer's side, file permissions protect it (Docker secret as a file, not
as an environment variable, which docker inspect shows). Whoever can read the file has root
on the server anyway and could copy the model straight from the volume. Above all, the token
can do little: read only, only this customer's models, every download logged, revocable at
once. What I would improve: one token per server and regular rotation.
-->

---

## First start and restart

The image holds only software. On start the container looks at its volume. If the model is missing, it downloads it from the Model Hub itself and checks every file. After that, a restart downloads nothing.

| State of the Docker volume | What the server does | Until the service is ready |
|---|---|---|
| Empty | Download the model and check every file | 38 s |
| Model present | Load the model from the volume | 5 s |

<span class="small">Local Docker test on a MacBook with a 1.6 GB model.</span>

<!--
Docker image without the model. The download first goes into a temporary directory. After a
successful SHA-256 check, the server moves it atomically to its final place. A lock prevents
parallel downloads of the same version. After an interruption Docker can restart the
container and resume the download. An invalid token needs a person to step in (exit code 5).
-->

---

## Classifying and writing answers

```
"Our invoice #4411 is overdue, please pay within 7 days."

BART  (labels: technology, finance, sports)  →  finance 0.91 · technology 0.07 · sports 0.02
Qwen  (asked for a short reminder)           →  "Please pay our invoice #4411 by the end of
                                                 the next business day."
```

Whether a model classifies or writes text is set in its `config.json`. The hub and the Manifest stay the same.

<!--
Inference Server and language model. bart-large-mnli classifies without training; the
application supplies the labels. Qwen2.5-0.5B-Instruct is the language model. Measured: about
0.23 s per classification directly on the MacBook, 4–5 s for a short Qwen answer on the CPU.
The other endpoint answers 409. Inputs and answers never appear in the logs.
Under overload the server returns HTTP 503 with Retry-After.
-->

---

## How the server switches from v1 to v2

1. I assign **v2** to the customer in the hub. The server asks for its version **every 5 minutes**, because the firewall allows only outbound connections.
2. It downloads and checks **v2** in the background. **v1** keeps handling all requests.
3. As soon as **v2** is ready in memory, new requests go to **v2**. Running requests finish on **v1**.

If loading fails, **v1** stays active.

<!--
Zero-downtime updates. During the switch, both models briefly have to fit in memory.
For a rollback I assign v1 again. As long as v1 is on the volume, there is no download.
Anyone who wants to schedule updates themselves pins a version (INFERENCE_MODEL_VERSION).
The interval is configurable (INFERENCE_UPDATE_INTERVAL_SECONDS, default 300). Shorter means
updates and rollbacks take effect sooner, at the cost of more requests to the hub. In the test
it was 3 s.

Question: Why no push or webhook?
No port may be open on the customer's side, and the firewall doesn't let incoming connections
through. Polling needs only the Customer Token, which the server already has.

Question: What if a bad version gets assigned?
It reaches all of the customer's servers on their next check. Rollback: assign the old
version, effective with the next check, no download. A version that doesn't load is never
taken over (in the test: broken v4, v3 kept running). A version that loads but classifies
worse is caught beforehand by evaluate (next slide). A staged rollout, one server first,
isn't possible yet: the assignment applies to the whole customer.
-->

---

## Before assigning: is the new version good enough?

```
$ inference-server evaluate --dataset eval/classifier-sample.jsonl \
      --model-dir bart-large-mnli/v3 --baseline-dir bart-large-mnli/v1
bart-large-mnli v3: accuracy 0.95 (38/40)
  line 6: expected finance, got praise
  line 24: expected complaint, got technology
baseline bart-large-mnli v1: accuracy 0.95 (38/40)
PASSED: bart-large-mnli v3 can be assigned                    → exit code 0, assign

$ inference-server evaluate ... --model-dir bart-large-mnli/v3 --min-accuracy 0.97
FAILED, don't assign bart-large-mnli v3:
  accuracy 0.95 is below the minimum 0.97                     → exit code 6, don't assign
```

<span class="small">On our side, before `model-hub assign`. Classifiers only. 40 made-up sample texts, 8 per label. Output shortened.</span>

<!--
Until now the system only caught versions that don't load. evaluate runs the new and the
running version over the same test dataset: JSONL, one line per text with the correct label.
All labels in the file are candidates for every text. A text counts as correct if the top
label matches.
Exit code 6 if the new version gets fewer right than the baseline or falls below
--min-accuracy. That way a script can do "evaluate && model-hub assign". assign itself checks
nothing, so a rollback is never blocked (ADR 0009).
The two errors are honest: "revenue up 12 percent" sounds like praise, "technician never
showed up" pulls towards technology. Zero-shot depends on the wording of the labels.
Limits: classifiers only; a language model has no single right answer. The sample set shows
the method; for a customer you need a few hundred real texts labelled by people. The texts
never appear in the output, only line numbers.
In the demo, v3 and v1 are the same files, which is why they score the same. The second run
shows the failure: with a minimum accuracy of 0.97, the same version fails.
assign checks nothing itself: the exit code is a rule for whoever assigns, or for a script
"evaluate && model-hub assign". It isn't enforced.
-->

---

## Before and after

| | Model in the image (before) | Now |
|---|---|---|
| New Model Version | New image, restart, offline until loaded | Switch in the background, **0 failed requests** |
| Rollback | Pull the old image, restart | Assign the old version, **1 s**, no download |
| New software | Download image including model, restart | Image without model, **5 s** until ready |

<span class="small">Local tests under constant load. The test server checked for updates every 3 s; the default is every 5 min.</span>

<!--
Zero-downtime updates. From assignment to switch took 7–10 s. The five minutes decide when
the server starts the update or rollback. The values depend on hardware and network. /ready
stayed at HTTP 200 during the switch.
New software still needs a restart, but it is short, because the model stays on the volume.
-->

---

## How it fits a common stack

| Building block | Status |
|---|---|
| FastAPI | Model Hub and Inference Server, both with an OpenAPI description |
| Hugging Face | Plain `save_pretrained()` folders, loaded offline. Only safetensors: hub and server check this |
| Docker | Two images without root, model on a volume, images in `ghcr.io` |
| Azure | **Designed, not built:** Blob Storage, Container Apps, Key Vault |

<!--
Only safetensors, enforced twice: when publishing, the hub accepts only .safetensors, .json,
.txt, .model and .md (ALLOWED_SUFFIXES); a .bin file is rejected. When loading, the server
calls from_pretrained with use_safetensors=True and trust_remote_code=False.
Reason: pickle files (.bin, .pt) can run code when loaded, and some models bring their own
Python code. Both would run on the customer's server. Offline: local_files_only and
HF_HUB_OFFLINE=1, the library never tries to reach huggingface.co.
A pickle model we convert to safetensors once on our side; after that it is a normal
Model Version.

I deliberately didn't build Azure: everything could be proven locally, and storage sits
behind an interface (storage.py), so Blob Storage gets added in one place. The hub then
streams from Blob Storage instead of redirecting. Also needed: HTTPS on the subdomain
(Container Apps with a managed certificate), secrets in Key Vault, access to Blob via
Managed Identity.

Question: What does the hub need to run several instances?
Tokens and assignments currently live in JSON files with a local lock file. That works only
with one instance. Next step SQLite; for several instances a shared database (PostgreSQL or
Table Storage), rate limits with a shared counter or at Front Door.

Question: What does it cost if every download goes through Azure?
Outbound traffic from Azure is charged per GB (check the price list; order of magnitude a few
cents). Calculation: model size × customers × versions. Example 12 GB × 50 customers × 4
versions a year = 2.4 TB. A server downloads each version only once; rollbacks cost nothing.
With growth, put Front Door in front on the same domain.
-->

---

## The options there were

| Decision | Chosen | Alternative |
|---|---|---|
| Where do the models live? | **Own Model Hub:** one domain, tokens revocable one by one. Costs a service and bandwidth. | OCI artifacts in the registry: no own domain needed |
| How does the model get into the container? | **Download in the same container:** one image, one command | Init container: better on Kubernetes |
| How does the version switch? | **Inside the running process:** no proxy | Blue-green with a proxy: also switches software without a pause |

<!--
ADR 0001, 0004, 0006. Blob links with SAS point to *.blob.core.windows.net, a second domain;
the firewall blocks them, and a single link can't be revoked.
Private repo on huggingface.co: also a second domain. Hugging Face–compatible API: we would
have to rebuild internal APIs. Full comparison in docs/model-hosting-options.md.

Question: Why not OCI artifacts, they need no domain at all?
The constraint is one (sub)domain. OCI depends on the customer's registry supporting
artifacts, access is only as fine-grained as the registry accounts, and it needs ORAS.
If the registry is open anyway and we get no domain, it is the best alternative.

Question: Why not Kubernetes or blue-green?
The customer runs one container with docker compose. Blue-green means running a proxy and a
coordinator at the customer. The gain would only be for software updates, and the restart
takes 5 s. On Kubernetes, a rolling update with a readiness probe would be the natural way
(ADR 0006).
-->

---

## What the architecture costs in operation

- At **50 Mbit/s** the first download of a 12 GB model takes about **32 minutes**.
- During the switch both models are loaded: a 12 GB model briefly needs about **24 GB**.
- An assignment reaches all of the customer's servers on their next check; switching one server first isn't possible yet.
- If the hub goes down, an Inference Server that has already loaded its model keeps running. Downloads and updates wait.

<!--
Operating costs and limits. All downloads go through the hub: that keeps them on the same
domain, but costs bandwidth. On the CPU, a container handles one request after another.
If the process is killed during the switch for lack of memory, it starts on the old version;
a marker file prevents a restart loop.
-->

---

## Several containers on one server

| Resource | Already built | Set in operation (configuration, no code) |
|---|---|---|
| Memory | After running out of memory, restart on the old version | Plan for the sum of the peaks during switches |
| CPU and GPU | – | Set cores and threads per container, assign GPUs |
| Shared volume | Only one container downloads. Space is checked beforehand. | Room for three versions per model |
| Throughput | `/ready` for health checks | Several copies behind a proxy |

Order: memory first, then CPU, then copies for throughput.

<!--
The download lock and the disk space check are built. compose.yaml currently sets no CPU
limits: torch takes all cores in every container, and three containers then fight over the
same ones. So set cpus and OMP_NUM_THREADS per container. With pinned, different versions on
one volume, INFERENCE_DELETE_OLD_VERSIONS=false. Limit logs (max-size) and collect them
centrally. With many containers, k3s is worth it.
-->

---

## Not built yet: the next steps

1. **Azure.** Models in Blob Storage, tokens in a database. The hub keeps serving over the same domain.
2. **Staged rollout.** One server first, check response times and error rate there. That needs assignments per server instead of per customer.
3. **Train on customer data.** A fine-tuned classifier with fixed labels is more accurate and faster than zero-shot.
4. **Narrower keys.** One Customer Token per server, one API Key per application, rate limits.

<!--
Nothing on this slide exists today. Everything before it is built and measured.
On 1: JSON files with a lock file work only with one hub instance. Azure is designed; storage
sits behind storage.py.
On 2: evaluate checks beforehand on the test dataset, but real customer texts look different.
That's why one server first, in addition.
On 3: zero-shot runs once per label, a fine-tuned model once per text. It ships as a new
Model Version, and evaluate shows whether it beats BART.
On 4: today one token per customer and one API Key for all of the customer's applications.
Further topics: signed Manifests, quantisation or GPU, a benchmark for language models.
-->

---

## How I worked

- Each part as its own PR, with proof from a real run
- End-to-end scripts that fail on any deviation
- CI with 100 % line and branch coverage, over **500 tests**, dependency and image scans
- Nine ADRs with the rejected alternatives
- A label on the PR sets the version; release and image are created on merge

<!--
223 tests in the Model Hub, 313 in the Inference Server. Tests run without network; the hub
is mocked. pip-audit and Trivy in CI, GitHub Actions pinned to commit SHAs.
A glossary keeps the terms the same in code, docs and commits.
-->

---

## Demo

```bash
./demo.sh up            # start hub and Inference Server, download the model
./demo.sh chat "Text"   # send text to the active model (examples: next slide)
./demo.sh classifier    # switch to the classifier, ./demo.sh llm switches back
./demo.sh update        # roll out a new Model Version, the old one keeps answering
./demo.sh rollback      # previous version, no download
./demo.sh status        # which version answers, which one is assigned
```

<!--
Run ./demo.sh up once beforehand so the images and model are there (the first run takes
minutes). Also run ./demo.sh classifier once so bart-large-mnli is already downloaded, then
./demo.sh llm to switch back. If the demo fails: jump back to "Before and after"; the numbers
come from inference/scripts/e2e_updates.sh.
Without text, ./demo.sh chat starts a chat in the terminal; /exit ends it.
-->

---

## Demo · Both models in the chat

```
$ ./demo.sh chat "Summarise in one sentence: Our invoice #4411 is overdue, please pay within 7 days."
assistant (qwen2.5-0.5b-instruct v1): Please pay our invoice #4411 by the end of next week.
   [3.9 s, 17 tokens, finish_reason=stop]

$ ./demo.sh classifier
$ ./demo.sh chat "The new graphics card runs every 4K game at 120 fps."
classifier (bart-large-mnli v3):  technology 0.91 · praise 0.07 · complaint 0.01 · sports 0.01
   [1.3 s]

$ ./demo.sh chat "Our invoice #4411 is overdue, please pay within 7 days."
classifier (bart-large-mnli v3):  finance 0.51 · complaint 0.43 · technology 0.04
   [1.3 s]
```

<span class="small">Local run in Docker on a MacBook, output shortened. Labels: finance, technology, sports, complaint, praise.</span>

<!--
Same pipeline, two kinds of model: which model answers is decided by its config.json. The
other endpoint answers 409.
The payment reminder is close: finance 0.51 against complaint 0.43. Both labels fit, and with
zero-shot the result depends on which labels you offer and how they are worded. With /multi in
the chat, several labels may fit at once. A classifier fine-tuned on customer data with fixed
labels would be clearer here (slide "Not built yet: the next steps").
Qwen runs on the CPU: 4–6 s for a short answer. The classifier in Docker about 1 s.
-->

---

## Recap: all decisions

<style scoped>
  section { padding: 40px 60px; }
  h2 { margin-bottom: 0.2em; }
  table { font-size: 22px; line-height: 1.2; }
  td, th { padding: 4px 10px; }
</style>

| Decision | Why |
|---|---|
| **Own Model Hub**, serves files itself | Redirect to Blob/CDN = second domain, firewall blocks it |
| **Model Versions immutable**, SHA-256 per file | Updates download only what's new, every byte checkable |
| **Only safetensors**, never `trust_remote_code` | Pickle can run code when loaded |
| **Customer Tokens hashed**, constant-time comparison | A leaked token file reveals nothing |
| **Zero-shot**: labels come with the request | One model for any classification, no training |
| **Size on every start, SHA-256 once on download** | Fast start even at 12 GB |
| **Image without model**, download only from the hub | Small image, never half-loaded, runs offline |
| **Hub assigns the version**, server asks every 5 min | Outbound only, no open port, rollback = assign |
| **Switch inside the running process** | One container, no proxy, no downtime |
| **Language model = normal Model Version** | `config.json` picks the endpoint, everything else the same |
| **Measure before assigning** (exit code 6) | What loads can still classify worse |
| **PR label sets the software release** | Version, changelog and image automatically |

<!--
One sentence to take away: one domain, one container, one image with software only. The model
arrives once, checked byte for byte, and runs offline. The hub decides the version, the server
switches without downtime and rolls back instantly, and a new classifier first has to beat the
running version.
Order of the rows = ADR 0001, hard rules (immutable versions, safetensors, hashed tokens),
then ADR 0002 to 0007, 0009, 0008.
-->

---

<!-- _paginate: false -->

# Questions?
