"""Prepares the local Model Hub inside Docker: the `setup` service of the root compose.yaml.

Does what README section 4, steps 2 to 5, do by hand, so `docker compose up` needs nothing
but Docker on the host:

  1. download the model from Hugging Face (pinned revision; safetensors, config and
     tokenizer only, nothing that can run code) and check every file's size and checksum
     against what Hugging Face lists for that revision
  2. publish it as Model Version v1 on the Model Hub (Manifest with every sha256)
  3. create a Customer Token for the customer "demo" and an API Key for the Inference Server
  4. assign v1 to the customer "demo"

Every step is skipped when it's already done, so this runs again on each `docker compose up`
in a second. It runs in the Model Hub image (standard library and the `model-hub` CLI) and
writes only to the volume mounted at /data:

  /data/models, /data/tokens   the Model Hub's data (the hub mounts these read-only)
  /data/downloads/<model>      the files from Hugging Face
  /data/inference              Customer Token and API Key, for the Inference Server only

The models come from scripts/models.json, which ./demo.sh reads too.

This is our side's preparation for a local run, not part of the customer's setup: on the
customer's server only the Inference Server runs (ADR 0004).
"""

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import urllib.request
from http.client import HTTPResponse
from pathlib import Path
from typing import NamedTuple

DATA = Path("/data")
DOWNLOADS = DATA / "downloads"
INFERENCE_SECRETS = DATA / "inference"
MODELS_FILE = Path("/scripts/models.json")
CUSTOMER = "demo"
VERSION = "v1"
HUGGING_FACE = "https://huggingface.co"


class ModelSource(NamedTuple):
    """Where a model comes from on Hugging Face: one entry of scripts/models.json."""

    repo: str
    revision: str
    files: tuple[str, ...]


class Expected(NamedTuple):
    """What Hugging Face lists for one file of the pinned revision."""

    size: int
    sha256: str | None  # large (LFS) files
    git_sha1: str  # every file: the git blob id


def say(text: str) -> None:
    print(f"==> {text}", flush=True)


def load_models() -> dict[str, ModelSource]:
    rows = json.loads(MODELS_FILE.read_text())
    return {
        name: ModelSource(row["repo"], row["revision"], tuple(row["files"]))
        for name, row in rows.items()
    }


def hub(*args: str) -> str:
    # fixed command from the image's PATH, arguments from this script only
    command = ["model-hub", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603


def open_hugging_face(path: str) -> HTTPResponse:
    # always https://huggingface.co plus a path built from scripts/models.json
    url = HUGGING_FACE + path
    request = urllib.request.Request(url, headers={"User-Agent": "model-setup"})  # noqa: S310
    return urllib.request.urlopen(request, timeout=60)  # noqa: S310


def expected_files(source: ModelSource) -> dict[str, Expected]:
    with open_hugging_face(f"/api/models/{source.repo}/revision/{source.revision}?blobs=true") as r:
        info = json.load(r)
    if info.get("sha") != source.revision:
        raise RuntimeError(f"Hugging Face answered for revision {info.get('sha')!r}")
    listed = {
        item["rfilename"]: Expected(
            item["size"], (item.get("lfs") or {}).get("sha256"), item["blobId"]
        )
        for item in info["siblings"]
    }
    missing = [name for name in source.files if name not in listed]
    if missing:
        raise RuntimeError(f"not in {source.repo}@{source.revision}: {', '.join(missing)}")
    return {name: listed[name] for name in source.files}


def check_file(path: Path, expected: Expected) -> None:
    """Size, then sha256 (LFS files) or the git blob sha1 (small files)."""
    size = path.stat().st_size
    if size != expected.size:
        raise RuntimeError(f"{path.name}: {size} bytes, Hugging Face lists {expected.size}")
    sha256 = hashlib.sha256()
    git_sha1 = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False)
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            sha256.update(chunk)
            git_sha1.update(chunk)
    if expected.sha256 is not None:
        if sha256.hexdigest() != expected.sha256:
            raise RuntimeError(f"{path.name}: sha256 differs from Hugging Face")
    elif git_sha1.hexdigest() != expected.git_sha1:
        raise RuntimeError(f"{path.name}: checksum differs from Hugging Face")


def download(model: str, source: ModelSource) -> Path:
    """Download into <model>.part/, check each file, rename the folder once all are there."""
    target = DOWNLOADS / model
    if target.is_dir():
        print(f"   already there: {target}")
        return target
    expected = expected_files(source)
    part = DOWNLOADS / f"{model}.part"
    part.mkdir(parents=True, exist_ok=True)
    for name in source.files:
        path = part / name
        if path.exists():  # downloaded and checked by an earlier, interrupted run
            continue
        print(f"   {name}", flush=True)
        incomplete = part / f"{name}.incomplete"
        with (
            open_hugging_face(f"/{source.repo}/resolve/{source.revision}/{name}") as response,
            incomplete.open("wb") as out,
        ):
            shutil.copyfileobj(response, out, length=1 << 20)
        try:
            check_file(incomplete, expected[name])
        except RuntimeError:
            incomplete.unlink()
            raise
        incomplete.rename(path)
    part.rename(target)
    print("   size and checksum of every file match Hugging Face")
    return target


def publish(model: str, source_dir: Path) -> None:
    # A Model Version counts as published once its manifest exists (hub storage.py); the
    # CLI has no command to ask, and publishing twice fails because versions never change.
    if (DATA / "models" / model / VERSION / "manifest.json").is_file():
        print(f"   already published: {VERSION}")
        return
    hub("publish", str(source_dir), "--model", model, "--version", VERSION)
    print(f"   published: {VERSION} (Manifest with the size and sha256 of every file)")


def has_content(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def write_secret(path: Path, text: str) -> None:
    """Write to a new 0600 file, then rename it, so a crash never leaves a half-written key."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    tmp.replace(path)


def ensure_customer_token(models: list[str]) -> None:
    """One Customer Token for every model; replaces older ones that lack a model (like demo.sh)."""
    mine = [
        token
        for token in json.loads(hub("token", "list"))
        if token["customer"] == CUSTOMER and not token.get("revoked_at")
    ]
    covered = any("*" in t["models"] or set(models) <= set(t["models"]) for t in mine)
    token_file = INFERENCE_SECRETS / "hub_token"
    if covered and has_content(token_file):
        print("   Customer Token already there")
        return
    # prints "created tok_… for demo, models: …" and then the Customer Token itself, once
    out = hub("token", "add", "--customer", CUSTOMER, "--models", ",".join(models)).splitlines()
    write_secret(token_file, out[-1] + "\n")
    for token in mine:
        hub("token", "revoke", token["id"])
    print(f"   {out[0]} (the Model Hub stores only its hash)")
    if mine:
        print(f"   older Customer Token revoked: {', '.join(t['id'] for t in mine)}")


def ensure_api_key() -> None:
    key_file, env_file = INFERENCE_SECRETS / "api_key", INFERENCE_SECRETS / "inference.env"
    if not (has_content(key_file) and has_content(env_file)):
        key = secrets.token_urlsafe(32)
        write_secret(env_file, f"INFERENCE_API_KEY={key}\n")
        write_secret(key_file, key + "\n")
    print("   API Key: docker compose exec inference cat /run/setup/api_key")


def assign(model: str) -> None:
    for item in json.loads(hub("assignments", "list")):
        if item.get("customer") == CUSTOMER and item.get("model") == model:
            print(f"   already assigned: {item.get('version')}")
            return
    out = hub("assign", "--customer", CUSTOMER, "--model", model, "--version", VERSION)
    print(f"   {out.strip()}")


def main() -> int:
    models = load_models()
    model = os.environ.get("INFERENCE_MODEL_NAME", "")
    if model not in models:
        choices = ", ".join(models)
        print(f"error: INFERENCE_MODEL_NAME={model!r}, choose one of: {choices}", file=sys.stderr)
        return 2
    say(f"1/4 Download {model} from Hugging Face (only the first time)")
    source_dir = download(model, models[model])
    say(f"2/4 Publish {model} as Model Version {VERSION}")
    publish(model, source_dir)
    say("3/4 Create the Customer Token and the API Key")
    INFERENCE_SECRETS.mkdir(exist_ok=True)
    INFERENCE_SECRETS.chmod(0o700)
    ensure_customer_token(list(models))
    ensure_api_key()
    say(f"4/4 Assign {model} {VERSION} to the customer {CUSTOMER!r}")
    assign(model)
    say("Setup done; the Inference Server gets the model from the Model Hub (first start only).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
