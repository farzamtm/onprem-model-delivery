"""Command-line tool for operating the Model Hub.

    model-hub publish ./bart-large-mnli --model bart-large-mnli --version v1
    model-hub token add --customer acme --models bart-large-mnli
    model-hub token list
    model-hub token revoke tok_1a2b3c4d
    model-hub assign --customer acme --model bart-large-mnli --version v1
    model-hub unassign --customer acme --model bart-large-mnli
    model-hub assignments list
    model-hub serve --host 0.0.0.0 --port 8080
    model-hub --env-file /etc/model-hub/.env serve
    model-hub openapi > docs/openapi.json

Paths default to the MODEL_HUB_STORAGE_DIR, MODEL_HUB_TOKENS_FILE and
MODEL_HUB_ASSIGNMENTS_FILE settings, read from environment variables or a .env file.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from model_hub.assignments import AssignmentNotFoundError, AssignmentStore, dump_assignments
from model_hub.config import Settings
from model_hub.manifest import build_manifest
from model_hub.names import ModelVersion
from model_hub.storage import NotFoundError, VersionExistsError, create_storage
from model_hub.tokens import TokenNotFoundError, TokenStore, dump_records


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="model-hub", description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, help="settings file (default: ./.env if present)")
    parser.add_argument("--storage-dir", type=Path, help="override MODEL_HUB_STORAGE_DIR")
    parser.add_argument("--tokens-file", type=Path, help="override MODEL_HUB_TOKENS_FILE")
    parser.add_argument("--assignments-file", type=Path, help="override MODEL_HUB_ASSIGNMENTS_FILE")
    commands = parser.add_subparsers(dest="command", required=True)

    publish = commands.add_parser("publish", help="publish a model folder as a new Model Version")
    publish.add_argument("source", type=Path, help="folder created by save_pretrained()")
    publish.add_argument("--model", required=True)
    publish.add_argument("--version", required=True)

    token = commands.add_parser("token", help="manage Customer Tokens")
    actions = token.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="create a token (shown only once)")
    add.add_argument("--customer", required=True)
    add.add_argument("--models", required=True, help="comma-separated model names, or '*'")
    actions.add_parser("list", help="list tokens (without secrets)")
    revoke = actions.add_parser("revoke", help="revoke one token")
    revoke.add_argument("token_id")

    assign = commands.add_parser(
        "assign", help="set the Model Version a customer's Inference Servers should serve"
    )
    assign.add_argument("--customer", required=True)
    assign.add_argument("--model", required=True)
    assign.add_argument("--version", required=True)
    unassign = commands.add_parser("unassign", help="remove a customer's Assigned Version")
    unassign.add_argument("--customer", required=True)
    unassign.add_argument("--model", required=True)
    assignments = commands.add_parser("assignments", help="show Assigned Versions")
    assignments.add_subparsers(dest="action", required=True).add_parser(
        "list", help="list all Assigned Versions"
    )

    commands.add_parser("openapi", help="print the OpenAPI description of the HTTP API")

    serve = commands.add_parser("serve", help="run the hub HTTP server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.env_file and not args.env_file.is_file():
        print(f"error: settings file not found: {args.env_file}", file=sys.stderr)
        return 1
    settings = Settings(_env_file=args.env_file) if args.env_file else Settings()
    if args.storage_dir:
        settings.storage_dir = args.storage_dir
    if args.tokens_file:
        settings.tokens_file = args.tokens_file
    if args.assignments_file:
        settings.assignments_file = args.assignments_file

    try:
        if args.command == "publish":
            return _publish(settings, args)
        if args.command == "token":
            return _token(settings, args)
        if args.command in ("assign", "unassign", "assignments"):
            return _assignment(settings, args)
        if args.command == "openapi":
            return _openapi(settings)
        return _serve(settings, args)
    # ValueError also covers InvalidNameError, UnsafeModelError and the Invalid…FileErrors.
    except (
        ValueError,
        VersionExistsError,
        TokenNotFoundError,
        AssignmentNotFoundError,
        FileNotFoundError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:  # e.g. a read-only volume or a file owned by another user
        print(f"error: {exc.strerror or exc}: {exc.filename or ''}".rstrip(": "), file=sys.stderr)
        return 1


def _publish(settings: Settings, args: argparse.Namespace) -> int:
    manifest = build_manifest(args.source, args.model, args.version)
    create_storage(settings).publish(args.source, manifest)
    summary = {
        "model": manifest.model,
        "version": manifest.version,
        "files": len(manifest.files),
        "total_bytes": manifest.total_size,
    }
    print(json.dumps(summary, indent=2))
    return 0


def _token(settings: Settings, args: argparse.Namespace) -> int:
    store = TokenStore(settings.tokens_file)
    if args.action == "add":
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        record, token = store.add(args.customer, models)
        print(f"created {record.id} for {record.customer}, models: {', '.join(record.models)}")
        print("store this token now, it will not be shown again:", file=sys.stderr)
        print(token)
    elif args.action == "list":
        print(dump_records(store.records()))
    else:
        record = store.revoke(args.token_id)
        print(f"revoked {record.id} ({record.customer})")
    return 0


def _assignment(settings: Settings, args: argparse.Namespace) -> int:
    store = AssignmentStore(settings.assignments_file)
    if args.command == "assignments":
        print(dump_assignments(store.records()))
    elif args.command == "unassign":
        removed = store.unassign(args.customer, args.model)
        print(f"unassigned {removed.model} {removed.version} from {removed.customer}")
    else:
        model_version = ModelVersion(args.model, args.version)
        _require_published(settings, model_version)
        # Read the tokens before saving: if their file is broken, nothing is assigned.
        warning = _no_token_warning(settings, args.customer, args.model)
        new, previous = store.assign(args.customer, model_version)
        was = previous.version if previous else "none"
        print(f"assigned {new.model} {new.version} to {new.customer} (was: {was})")
        if warning:
            print(warning, file=sys.stderr)
    return 0


def _require_published(settings: Settings, model_version: ModelVersion) -> None:
    """Refuse to assign a Model Version that Inference Servers couldn't download."""
    try:
        create_storage(settings).read_manifest(model_version)
    except NotFoundError:
        raise ValueError(
            f"Model Version {model_version} is not published; publish it first"
        ) from None


def _no_token_warning(settings: Settings, customer: str, model: str) -> str | None:
    """An assignment only reaches Inference Servers whose token may use the model."""
    records = TokenStore(settings.tokens_file).records()
    if any(r.active and r.customer == customer and r.allows(model) for r in records):
        return None
    return (
        f"warning: no active token of {customer} may download {model}; "
        "the assignment has no effect until one does"
    )


def _openapi(settings: Settings) -> int:
    from model_hub.api import create_app

    print(json.dumps(create_app(settings).openapi(), indent=2))
    return 0


def _serve(settings: Settings, args: argparse.Namespace) -> int:
    from model_hub.api import create_app
    from model_hub.logs import log_config

    uvicorn.run(
        create_app(settings),
        host=args.host,
        port=args.port,
        log_config=log_config(settings.log_level),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
