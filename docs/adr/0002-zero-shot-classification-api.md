---
status: accepted
---

# The Inference Server offers zero-shot classification: callers send the candidate labels

> **Update (inference-server 0.6.0):** the endpoints were renamed: `/v1/classify` → `/v1/model/classifier`, `/v1/generate` → `/v1/model/generative`. The decision below is unchanged; the old paths in its text are kept as written.

The Inference Server classifies with `facebook/bart-large-mnli`, an NLI model, through the
zero-shot pipeline. So `/v1/classify` takes the texts **and** the candidate labels, and returns a
score for every label. The labels are not fixed in the model.

## Why

- The model is already published as a Model Version on the Model Hub (1.6 GB, checksums
  verified), so the download on first start can show the whole chain hub → download → inference with no new model.
- It fits the suggested model size (500 MB to 12 GB) and is large enough that shipping it
  inside the image hurts, which is the problem this project solves.
- One model serves any labelling need; a new set of labels doesn't need a new Model Version.

## Considered options

- **Fixed-label classifier** (e.g. a fine-tuned sentiment model): faster (one forward pass per text
  instead of one per label) and the labels are guaranteed. Rejected for now: needs a new model on the
  hub and limits the demo to its labels. Can be added later as a second endpoint.

## Consequences

- The API contract includes `labels`. Switching to a fixed-label model later means a new endpoint
  or a breaking change for the customer's applications.
- Cost grows with the number of labels (one model pass per text and label), so the number of
  labels per request is limited (`INFERENCE_MAX_LABELS`).
- Scores depend on how labels are worded; callers should test their labels.
