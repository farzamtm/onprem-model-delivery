---
status: accepted
---

# The Inference Server checks sizes at startup; sha256 checksums are checked once, at download

Every file in a Manifest has a sha256 checksum. The Inference Server does **not** re-hash the model on every start. At startup it checks the Manifest (names, paths, allowed file types) and that every listed file exists with exactly the listed size. The sha256 of each file is checked once, by the download step that fetches the Model Version from the Model Hub (ADR 0004), before the files are put in place.

The Manifest format and its rules are **copied** from the Model Hub into the Inference Server instead of shared. A test in the Inference Server (`tests/test_hub_rules.py`) reads the hub's source and fails if the copies drift apart.

## Why

- Hashing a 1.6 GB model takes seconds, and a 12 GB one much longer, on every restart. That delays readiness, which works against the goal of less downtime.
- A file can only be broken or changed in two ways: in transit, which the download step's sha256 check catches, or on disk afterwards. On-disk changes need write access to the customer's server, which a re-hash at startup wouldn't defend against anyway (whoever can change the weights can also change the Manifest).
- A size check is instant and catches the common real failure: a cut-off or incomplete download.
- Copying keeps the two projects independent while only one of them reads Manifests from outside. The plan was to share the code once the download on first start added a download client "that both sides need". Building it showed that only the Inference Server downloads; the hub only serves. So the copy stays, guarded by the drift test (see *Update* below).

## Considered options

- **Re-hash every file at startup:** strongest check, but slow for large models and adds little beyond the download-time check (see above).
- **Re-hash in the background after startup:** serves before the check finishes, so it would not stop a bad model from answering requests.
- **Share the Manifest code in a third package:** one source of truth, but a third uv project with its own CI, coverage and versioning, and both Docker builds would need it in their build context. Too much machinery for about 100 lines with one reader. Revisit when a second consumer appears (e.g. a hub admin tool or another client).

## Consequences

- The download step **must** check every sha256 and only put a Model Version in place after all files match. Since the download on first start was added, it does (ADR 0004). A model folder copied by hand is still trusted as is.
- The copied rules (name pattern, path rules, `ALLOWED_SUFFIXES`, sha256 format, Manifest file name) must stay in sync with `hub/src/model_hub/`. `tests/test_hub_rules.py` enforces this, and the Inference Server's CI also runs when the hub's `manifest.py` or `names.py` changes.
- An operator who suspects on-disk tampering can re-verify with `shasum -a 256` against the Manifest.

## Update (download on first start)

Sharing was planned for the download client and then dropped: the download client lives only in the Inference Server. Instead of a shared package, a drift test compares the copy with the hub's rules on the same inputs (allowed file types, names, paths, sha256 format). Changing the allowlist on one side only now fails CI before it can reach a customer.
