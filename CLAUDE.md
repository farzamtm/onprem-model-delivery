# CLAUDE.md

Portfolio project: deliver ML models to a customer's on-prem server whose firewall allows only the Docker registry and **one** of our domains. `README.md` explains in German how to run and use the project.

## Current scope

Stages 1–3: the **Model Hub** (`hub/`), a private, token-protected service on our subdomain that serves models, and the **Inference Server** (`inference/`), which classifies text on the customer's server with a Model Version from a local folder. Its Docker image holds no model and downloads the Model Version from the Model Hub on first start (Stage 3). **Stage 3.5**: updates without downtime (the Model Hub assigns a Model Version per customer, ADR 0005; an Inference Server without a pinned version polls for it and switches in the background, ADR 0006, `updater.py`) and a language model as a Model Version (`/v1/model/generative`, ADR 0007, `generator.py`; the model's `config.json` decides classify or generate, `engines.py`). **Stage 4**: the presentation, in German: `docs/task4-presentation.md` (write-up) and `slides/presentation.md` (Marp deck, build steps in `slides/README.md`). Keep changes inside the current tasks unless asked.

## Read before changing

- **Task summaries:** `docs/task1-model-hub.md`, `docs/task2-inference-server.md`, `docs/task3-docker.md` and `docs/task35-zero-downtime-updates.md`, what was built, why, and the proof. Update them when behaviour changes. `docs/task4-presentation.md`, its English version `docs/task4-presentation-en.md` and `slides/presentation.md` repeat their numbers and claims; update those too.
- **Architecture decisions:** `docs/adr/`. Read these before changing how models are hosted, served or authenticated. ADR 0001 explains why the hub streams files itself.
- **Hosting options and requirements:** `docs/model-hosting-options.md`, for comparing approaches or justifying trade-offs.
- **Domain terms:** `GLOSSARY.md`. Use its terms (Model Hub, Model Version, Manifest, Customer Token, Inference Server, API Key) in code, docs and commits.

## Hard rules

- **One domain:** every byte a customer downloads comes from the hub's own domain. The hub streams files to the client; any redirect to Blob Storage or a CDN on another host breaks the customer's firewall rule.
- **Model Versions never change once published.** A fix ships as a new version.
- **Every file in a Manifest has a sha256 checksum**, and clients check it when they download the file (`inference/src/inference_server/download.py`). The Inference Server checks only that files exist with the right size at startup (ADR 0003).
- **Models are served as `safetensors`** (pickle files can run code when loaded). Publishing accepts only the file types in `ALLOWED_SUFFIXES` (`hub/src/model_hub/manifest.py`); extend that allowlist only with formats that can't run code.
- **Customer Tokens are stored hashed** and compared in constant time. Secrets come from environment variables; `.env` files stay uncommitted.

## Working on the hub and the Inference Server

Both are uv projects, `hub/` and `inference/` (usage in their `README.md`). Before every commit, run from each project you changed:

```bash
uv run ruff check . && uv run ruff format --check . && uv run pytest
```

- `pytest` fails below **100% line and branch coverage** and on any warning. Cover new code with tests; CI enforces the same.
- **API change:** regenerate `docs/openapi.json` in the project (`uv run model-hub openapi > docs/openapi.json`, or `uv run inference-server openapi > docs/openapi.json`); a test fails while it's stale.
- **The Inference Server talks only to the Model Hub, and only to download:** the download step (Stage 3) and the updater's `GET …/assigned` (Stage 3.5) may call the configured Model Hub URL and nothing else. It follows no redirects, requires `https` (except an explicit local opt-in), and never logs the Customer Token. Serving stays offline: the model loads only from a local folder (`local_files_only`, `HF_HUB_OFFLINE`), only from safetensors, never with `trust_remote_code`. Tests block network access, so the hub is mocked in tests; keep it that way. Never log request texts, chat messages or generated answers.
- **Logging:** each project has a `logs.py` (UTC timestamps, request ids, one format for uvicorn too); keep the two alike. Log with `key=value`, quote values that come from the request (`%r`), and never log secrets or customer texts.
- **New dependency:** confirm the package is the genuine one (publisher, source repo), then run the `pip-audit` step from the project's CI workflow (`hub-ci.yml` or `inference-ci.yml`).
- **New GitHub Action:** pin it to a full commit SHA with the tag in a comment.

## Pull requests

Every PR needs a **human-readable description** and **proof that it works**:

- **Description:** plain language a reviewer outside the project can follow, using `GLOSSARY.md` terms. Say what changes and why, with a small diagram or file tree where it helps.
- **Proof:** real output from running the change, pasted into the PR. Show before and after: test results with the coverage table, scan results, and for behaviour changes the actual commands and responses (e.g. `curl` status codes, logs, matching checksums). Proof comes from a run made for this PR; describe only what was actually run.
- **Merge danger:** say whether the change is easy to undo, and what it could affect.


## Releases and versions

The **label** on a PR sets the versions of the hub and the Inference Server (ADR 0008, `.github/workflows/release.yml`, `.github/scripts/release.py`):

- Labels set the level of each project the PR changes: a **general** label (`major`, `minor`, `patch`, `no release`) for all changed projects, or a **project** label (`hub: patch`, `inference: minor`, `hub: no release`, …) that wins for its project. Every changed project needs exactly one level, and a PR that changes no project needs `no release`. The `Release label` check fails until that holds, and its summary shows what merging will release. `major` on a 0.x version gives 1.0.0. Set the label before merging: `main` isn't protected, so the check doesn't block a merge. A PR merged without a release label fails the Release workflow; fix the label and run that workflow by hand with the PR number. Re-running a release is safe: an already released PR isn't bumped again.
- **Merging releases every project whose folder the PR changes** (`hub/`, `inference/`) at its level. A PR mainly for one project that also touches the other (e.g. its README) labels that one `hub: no release` / `inference: no release`.
- The release workflow owns the version in each project's `pyproject.toml`, `uv.lock`, `docs/openapi.json` and `CHANGELOG.md`: it commits the bump to `main`, tags `<component>-v<version>` and creates the GitHub release. Don't change those versions by hand. The code reads the version from package metadata.
- PRs are **squash-merged**; the PR title becomes the commit message and the changelog line. Write it as a Conventional Commit, e.g. `feat(hub): add Azure Blob storage`; the `PR title` check enforces the format (the type no longer decides the version).
- These are versions of the **software**. Model Versions are separate and set with `model-hub publish`.
- **Images:** each release publishes the project's image to `ghcr.io/<owner>/model-hub` or `ghcr.io/<owner>/inference-server` with the version as tag, built from the release tag (`.github/workflows/publish-image.yml`). For a release without an image, run that workflow by hand with the project and version.

## Recording decisions

When a choice is hard to reverse, would surprise a future reader, and came from a real trade-off, add the next numbered ADR in `docs/adr/`.
