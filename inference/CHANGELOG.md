# Changelog

## 0.7.0 (2026-12-04)

### Features

* feat(inference): measure a classifier Model Version before it's assigned

## 0.6.0 (2026-12-03)

### Features

* feat(inference)!: rename the endpoints to /v1/model/classifier and /v1/model/generative

## 0.5.1 (2026-12-03)

### Fixes

* docs: Stage 4 presentation, German README and one-command demo

## 0.5.0 (2026-12-03)

### Features

* ci: choose the release level with a PR label instead of release-please

## 0.4.0 (2026-12-02)


### Features

* **inference:** serve a language model with /v1/generate

## 0.3.0 (2026-12-02)


### Features

* **inference:** answer 503 with Retry-After when the model is busy
* **inference:** switch to the Assigned Version without downtime

## 0.2.0 (2026-12-02)


### Features

* **inference:** Docker image that downloads the Model Version from the Model Hub on start


### Bug Fixes

* clearer logs and error handling in the Model Hub and Inference Server

## 0.1.0 (2026-12-01)


### Features

* **inference:** add inference server for text classification
