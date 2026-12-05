# Model hosting options

This compares the ways we could host our models privately for the on-prem customer.
The decision is recorded in [ADR 0001](adr/0001-own-model-hub-on-subdomain.md).

## The situation

- We ship an ML model (500 MB – 12 GB) to a customer's own server.
- The customer's firewall allows the Docker registry plus **exactly one domain** from us.
- Today the model is inside the Docker image, so every code update resends the whole model and causes long downtime.

## Requirements

| # | Requirement | What it means in practice |
|---|---|---|
| R1 | **One domain** | Every byte of the model must come from our one allowed address, e.g. `models.vendor.com`. A redirect to another address (such as `*.blob.core.windows.net`) is blocked by the customer's firewall. |
| R2 | **Token protection, revocable per customer** | Each customer gets its own token. We can switch off one customer's token right away without affecting anyone else. |
| R3 | **Fixed versions + manifest** | Each model version has its own folder that never changes, plus a manifest listing every file with its size and sha256 checksum. The customer downloads only versions it doesn't have yet, and can check that files arrived intact. |
| R4 | **Fits our stack** | FastAPI, Hugging Face, Docker, Azure. |
| R5 | **Download log** | We can see which customer downloaded which version, and when (for support, security and proof of delivery). |
| R6 | **Stays working long-term** | It doesn't depend on another company's internal APIs that can change without notice. |
| R7 | **Reasonable effort** | Can be built and run by a small team. |

## Options

### A. Our own FastAPI model hub + private Azure Blob Storage ✅ chosen

A small FastAPI service on our subdomain. It checks the customer's token, then **streams** the files from a private Blob container. It doesn't redirect, so the customer only ever talks to our one domain.

```
Customer server ──HTTPS + Bearer token──► models.vendor.com (FastAPI hub, Azure Container Apps)
                                              │ checks token (hashed, per customer, per model)
                                              │ streams the file, supports HTTP Range (resume)
                                              ▼
                                         Azure Blob Storage (private)
                                           models/<name>/<version>/manifest.json
                                           models/<name>/<version>/<files>
```

- **Pros:** meets R1–R6; full control over auth, logging and versioning; built only from tools already in our stack.
- **Cons:** one more service to run and watch; all download traffic passes through the hub, so its bandwidth is the limit; needs long timeouts and resume support for 12 GB files.

### B. Azure Blob Storage on a custom domain + SAS links

The customer downloads straight from Blob Storage using signed links (SAS) that have a password built in.

- **Pros:** almost no code; cheap; scales well.
- **Cons:**
  - Fails R1: SAS links point to `*.blob.core.windows.net`, and custom domains on Blob Storage don't support HTTPS without adding Azure Front Door or CDN.
  - Weak on R2: a link stays valid until it expires, and revoking it means changing the storage account keys for everyone.
  - Weak on R5: no per-customer download log.

### C. Hugging Face–compatible hub

Our hub copies the parts of Hugging Face's API that its tools call, so the customer sets `HF_ENDPOINT=https://models.vendor.com` and `from_pretrained()` works unchanged.

- **Pros:** meets R1–R5; nothing to change in the loading code; Hugging Face's caching works for free.
- **Cons:** fails R6. We'd be copying behaviour Hugging Face never promised to keep, so an update to `huggingface_hub` can break it without warning. It's also more work to build (R7).
- **Note:** Option A's design can add HF-compatible routes later if this becomes worth it.

### D. Model as an OCI artifact in the Docker registry (ORAS)

The model is pushed to the registry as an artifact, next to the images.

- **Pros:** needs **no extra domain at all**, because the registry is already allowed; versioning and layer reuse come with the registry.
- **Cons:** the scenario calls for a (sub)domain of our own; we'd depend on the customer's registry supporting OCI artifacts; auth reuses registry accounts, so we can't control access per model as precisely; needs the extra ORAS tool.
- **Note:** the strongest alternative if we were not granted a domain of our own.

### E. Hugging Face private repository

Upload the model to a private repo on huggingface.co.

- **Pros:** no work; versioning and tokens included.
- **Cons:** fails R1 outright, because `huggingface.co` would be a second domain. The model also leaves our own infrastructure.

## Comparison

| Requirement | A. Own hub + Blob | B. Blob + SAS | C. HF-compatible | D. OCI in registry | E. HF private |
|---|---|---|---|---|---|
| R1 One domain | ✅ | ⚠️ needs Front Door | ✅ | ✅ no domain needed | ❌ |
| R2 Revoke per customer | ✅ | ⚠️ | ✅ | ⚠️ | ✅ |
| R3 Versions + manifest | ✅ | ⚠️ build it yourself | ✅ | ✅ | ✅ |
| R4 Fits stack | ✅ | ✅ | ✅ | ⚠️ ORAS | ⚠️ |
| R5 Download log | ✅ | ❌ | ✅ | ⚠️ | ❌ |
| R6 Long-term stability | ✅ | ✅ | ❌ | ✅ | ✅ |
| R7 Effort | Medium | Low | High | Low–medium | None |

**Result:** only Option A meets all requirements. B is the cheapest but breaks the one-domain rule. D is the most interesting alternative if the one-domain approach were not required.
