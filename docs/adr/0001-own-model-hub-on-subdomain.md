---
status: accepted
---

# Host models on our own FastAPI hub on a subdomain, backed by private Azure Blob Storage

The customer's firewall allows only the Docker registry and exactly one domain from us, so models are served by our own small FastAPI hub on that subdomain (e.g. `models.vendor.com`). The hub checks a per-customer token and **streams** files from a private Azure Blob container. It never redirects, because a redirect to `*.blob.core.windows.net` would be a second domain and get blocked. Each model version lives in its own folder that never changes, with a sha256 manifest, so updates download only new versions and the customer can check every file.

## Considered Options

The full comparison is in [model-hosting-options.md](../model-hosting-options.md).

- **Blob Storage + SAS links:** rejected. The links point to a second domain, HTTPS on a custom domain needs Front Door, and a single customer's access can't be revoked.
- **Hugging Face–compatible hub (`HF_ENDPOINT`):** rejected for now. It copies an API Hugging Face never promised to keep, so `huggingface_hub` updates can break it. It can be added to this hub later as extra routes.
- **Model as an OCI artifact in the registry (ORAS):** rejected. It needs no extra domain, but the requirements ask for a (sub)domain, it depends on the customer's registry supporting artifacts, and access control per model is coarser.
- **Hugging Face private repo:** rejected. `huggingface.co` would be a second domain.

## Consequences

- Never "simplify" downloads into redirects to Blob or a CDN on another domain. That breaks the customer's firewall rule. Scaling has to stay on the same domain (e.g. Front Door in front of the hub).
- All model traffic passes through the hub, so the hub needs long timeouts and HTTP Range support (resumable downloads) for files up to 12 GB.
- We run and watch one more service; in return we get per-customer revocation and a log of every download.
- A published version is never overwritten; fixes ship as a new version.
