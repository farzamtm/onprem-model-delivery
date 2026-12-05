---
status: accepted
---

# The Model Hub assigns a Model Version per customer; Inference Servers poll for it

To roll a customer forward or back, we set their **Assigned Version** on the Model Hub (`model-hub assign --customer C --model M --version V`). Their Inference Servers ask `GET /v1/models/{model}/assigned` every few minutes with their Customer Token, download the new Model Version in the background and switch to it without downtime (the switch itself comes with the Inference Server's updater, ADR 0006). Rolling back is assigning the old version again. A customer can opt out by pinning `INFERENCE_MODEL_VERSION` on their server.

Assignments are stored per customer and model in `assignments.json` next to the tokens, written by the CLI on our side and re-read by the running hub when they change.

## Why

- **The customer's server starts every connection.** Their firewall allows outgoing traffic to our one domain only; nothing can reach in. Polling fits that, and needs no new secret or open port at the customer.
- **The Customer Token is enough.** It is read-only and already scoped per customer and model, so an Inference Server can learn its version but never change it, and one customer can't see another's.
- **One place to see and change rollouts.** Every poll is in the hub's audit log (`assignment customer=… version=…`), so we can tell which customers' servers are still asking and what they were told.
- **Rollback is cheap.** The previous Model Version stays on the customer's volume, so assigning it again only loads it.

## Considered options

- **Change the version on the customer's server and restart:** what a pinned version does. It has downtime, and needs someone with access to their server for every update.
- **An admin endpoint on the Inference Server** to trigger an update: a third secret (the API Key is shared by all of the customer's apps and mustn't switch models), a write surface on the customer's network, and the choice is lost on restart unless saved separately.
- **Push from the hub to the servers:** impossible through the customer's firewall.
- **A database for assignments:** more than a handful of customers don't need yet. The JSON file follows the tokens file (atomic writes, one writer at a time via a lock file, lenient reading while serving) and can move with it later.

## Consequences

- The hub is now the control point for which Model Version customers run. A wrong assignment rolls out to every server of that customer on their next poll. Assigning refuses unpublished versions, but nothing checks quality: that's a release decision. (Since ADR 0009, `inference-server evaluate` measures a classifier before it's assigned; `assign` itself still checks nothing.)
- Polling adds one small request per server every few minutes, and one log line each.
- `GET …/assigned` answers 404 for a model with no published version, so a typo in a server's settings doesn't look like "nothing assigned".
- The Inference Server side (updater, switch, cleanup) is [ADR 0006](0006-inference-server-switches-model-versions-in-process.md).
