# CLAUDE.md: Model Hub (`hub/`)

The root `CLAUDE.md` holds the hard rules, the commit checks and the release labels. This file adds what you only learn by reading across files. Usage and API: `README.md`.

## Rules the Inference Server copies

The rules in `names.py` and `manifest.py` are repeated in `../inference/src/inference_server/manifest.py`. `../inference/tests/test_hub_rules.py` loads the hub's two files from disk and compares suffixes, `MANIFEST_FILENAME`, the name and path rules, the sha256 format and the file-list rules.

- **A change to either file fails only the inference tests.** Run `uv run pytest` in `../inference` too, and change its copy in the same PR. CI does the same: `inference-ci.yml` triggers on these two hub files.
- **Keep `manifest.py` importing only `names.py` from the package.** The test loads it by swapping in `model_hub.names` by hand (`test_hub_rules.py:52-60`); a new package import breaks that loader.
- **Known, deliberate differences** (`test_hub_rules.py:9-11`): the hub accepts an empty file list and checks file types only at publish; the Inference Server refuses both when it reads a Manifest.
- **HTTP responses:** `../inference/tests/fake_hub.py` imitates the file API (Bearer auth, Manifest, `Range`, `/assigned`). A change to a response shape needs the same change there; nothing compares them automatically.
- **`logs.py`** differs from `../inference/src/inference_server/logs.py` only in names and docstrings. Change both; no test compares them.

## Tests

Reuse the fixtures before writing new setup code:

- `tests/conftest.py`: an autouse fixture points `MODEL_HUB_ASSIGNMENTS_FILE` into `tmp_path`, so `./data` never leaks into a test, and changes into `tmp_path`, so a developer's own `hub/.env` isn't read. `model_dir` (a fake model folder, with `.cache` and `.gitattributes` that publishing must skip), `storage`, `published` (`demo-model` v1 and v2, `other-model` v1).
- `tests/test_api.py`: `tokens`, `assignments`, `client` (`create_app(Settings(...))` with a small `chunk_size` so streaming spans several chunks) and `auth` (customer `acme`, `demo-model` only).

## Storage and token files

- **Live reload:** `jsonstore.py` re-reads tokens and Assigned Versions when the file's mtime or size changes, so `token add` and `assign` take effect without a restart. Serving is lenient: a broken file keeps the last good data and logs once (`api.py:60-70`). The CLI and startup are strict.
- **Writes** take a `flock` on `.<name>.lock`, write a 0600 temp file and `os.replace` it. New writers go through `jsonstore.py`.
- **Published** means `manifest.json` exists: publish copies into `.tmp-*` and renames (`storage.py:93-114`). Listings skip hidden entries.
- **Default paths differ:** `config.py` defaults to `./data/tokens.json`; Docker, the README and the e2e script use `data/tokens/tokens.json`. Pass paths explicitly in scripts.
- **A new storage backend** (e.g. Azure Blob) registers in `_BACKENDS` (`storage.py:117`) and still streams through the hub (ADR 0001).

## Security spots and their tests

- **Token check:** `tokens.py:106-112` compares against every record in constant time, then checks revocation. Keep the loop over all records.
- **Paths:** `names.validate_file_path` blocks traversal; the API also serves only files listed in the Manifest (`api.py:256-258`, `../v2` case in `test_api.py`).
- **Status codes:** an invalid name answers 404 (not 422), checked before scope; a model outside the token's scope answers 403.
- **Range:** `ranges.py` serves a single range; anything else gets the whole file, a start past the end gets 416.
- **Guard tests:** no redirects (`test_api.py:215`), API docs off by default (`test_api.py:319`).

## Docker

`compose.yaml` mounts `data/` read-only on a read-only root and runs as `HUB_UID`/`HUB_GID`, because `tokens.json` is 0600 and must stay readable on Linux. Compose turns API docs on; the image keeps them off (`MODEL_HUB_API_DOCS`).
