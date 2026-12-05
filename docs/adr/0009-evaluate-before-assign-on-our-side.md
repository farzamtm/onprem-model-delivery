---
status: accepted
---

# A classifier Model Version is measured on our side before it's assigned; `assign` stays unchecked

Before `model-hub assign`, we run `inference-server evaluate` on our side. It runs the new Model Version, and optionally the running one as a baseline, over the same labelled dataset (JSONL, one `{"text", "label"}` per line) and exits with code 6 if the new one gets fewer texts right than the baseline or falls below `--min-accuracy`. `model-hub assign` doesn't check anything; a script chains the two (`evaluate && model-hub assign …`). Only classifiers are measured.

## Why

- **A version that loads can still be worse.** The Inference Server already refuses a Model Version that fails its checksum or fails to load (ADR 0006). One that loads but classifies worse reached every server of the customer at their next check, and only a complaint would show it. ADR 0005 named this as the open consequence.
- **In the Inference Server project, because it runs models.** It reuses the server's own loading code: local folder only, safetensors only, never `trust_remote_code`. The Model Hub's image has no torch (233 MB) and stays that way.
- **A report and an exit code, not a gate in `assign`.** An emergency rollback must stay one command that can't be blocked by a missing report. The hub also stays free of evaluation results and their format.
- **Classifiers only.** A text has one expected label, so accuracy is a clear, explainable number. A language model has no single right answer per text.
- **"Not worse", counted in correct answers.** Comparing counts on the same dataset avoids rounding. A tie passes, so republishing the same weights passes.

## Considered options

- **`model-hub assign` refuses without a passing result** (e.g. a signed report next to the Model Version): safer against skipping the check, but it couples the hub to evaluation, and a rollback would need a report too.
- **A standalone script in `scripts/`:** less code in the package, but without tests and coverage, and free to load models differently from the server.
- **Evaluate inside the Inference Server before switching:** the customer's server would need our labelled dataset, and a failed check there means the bad version was already assigned. We'd learn about it from logs instead of before the rollout.
- **Also measure language models** (keywords in answers, or another model as a judge): fuzzy, and a judge model is a large dependency. Revisit when a language model is delivered to a customer.

## Consequences

- Skipping `evaluate` is possible; it's a release rule, not enforced. A release script or CI job that chains it before `assign` closes that gap.
- The sample dataset (`inference/eval/classifier-sample.jsonl`, 40 made-up texts, 8 per label) shows the method. It says little about a real customer: their own texts, labelled by people, replace it.
- Zero-shot scores depend on the label wording, so the dataset's labels should be the labels the customer's applications send.
- Both models are in memory during a run with a baseline, as during a switch.
- Exit code 6 can't be confused with the codes Docker restarts the server on (3, 4, 5).
