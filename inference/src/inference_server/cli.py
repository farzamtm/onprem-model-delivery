"""Command-line tool for the Inference Server.

    inference-server serve --host 0.0.0.0 --port 8000
    inference-server serve --env-file /etc/inference/.env --model-dir /models/bart/v1
    inference-server fetch                 # download the Model Version if it's missing
    inference-server serve --fetch         # the same, then serve (the Docker image does this)
    inference-server openapi > docs/openapi.json
    inference-server evaluate --dataset eval/classifier-sample.jsonl --model-dir NEW \
        --baseline-dir CURRENT           # measure a Model Version before assigning it

Settings come from INFERENCE_* environment variables or a .env file (see .env.example).
Without INFERENCE_MODEL_VERSION (and INFERENCE_MODEL_DIR), the server follows the
customer's Assigned Version on the Model Hub and updates without downtime (updater.py).
"""

import argparse
import json
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from pydantic import SecretStr, ValidationError

from inference_server.config import MIN_API_KEY_LENGTH, Settings, load_settings
from inference_server.download import DownloadError, fetch_model
from inference_server.evaluation import (
    EXIT_FAILED,
    DatasetError,
    ModelLoadError,
    evaluate,
    failures,
    labels_of,
    load_classifier,
    load_dataset,
    report,
)
from inference_server.logs import APP_LOGGER, configure_logging, log_config
from inference_server.manifest import ModelFolderError, load_manifest
from inference_server.updater import resolve_version


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="inference-server", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the HTTP server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument(
        "--fetch",
        action="store_true",
        help="first download the Model Version from the Model Hub if it's missing",
    )
    fetch = commands.add_parser(
        "fetch", help="download the Model Version from the Model Hub if it's missing"
    )
    for command in (serve, fetch):
        command.add_argument("--model-dir", type=Path, help="override INFERENCE_MODEL_DIR")
        command.add_argument(
            "--env-file", type=Path, default=Path(".env"), help="settings file (default: ./.env)"
        )
    commands.add_parser("openapi", help="print the OpenAPI description (default limits)")
    check = commands.add_parser(
        "evaluate",
        help="measure a classifier Model Version on a labelled dataset (exit 6 if it fails)",
    )
    check.add_argument(
        "--dataset", type=Path, required=True, help='JSONL file of {"text": ..., "label": ...}'
    )
    check.add_argument("--model-dir", type=Path, required=True, help="the Model Version to measure")
    check.add_argument(
        "--baseline-dir", type=Path, help="the Model Version it must not be worse than"
    )
    check.add_argument(
        "--min-accuracy", type=_fraction, help="lowest accepted accuracy, between 0 and 1"
    )
    return parser


def _fraction(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = -1.0
    if not 0.0 <= number <= 1.0:
        raise argparse.ArgumentTypeError(f"expected a number between 0 and 1, got {value!r}")
    return number


def _settings_error(exc: ValidationError, env_file: Path) -> str:
    lines = [
        f"INFERENCE_{'_'.join(str(p) for p in error['loc']).upper()}: {error['msg']}"
        for error in exc.errors()
    ]
    found = "found" if env_file.is_file() else "not found"
    lines.append(f"(settings file {env_file.resolve()}: {found}; see .env.example)")
    return "invalid settings:\n  " + "\n  ".join(lines)


def _stop_on_sigterm() -> None:
    """Make `docker stop` end a download at once.

    In a container this process is PID 1, and Linux doesn't deliver SIGTERM to a PID 1
    that has no handler for it, so Docker would wait 10 s and then kill it. Uvicorn
    installs its own handlers later, when it starts serving. Partial files stay on the
    volume and the next start resumes them.
    """
    signal.signal(signal.SIGTERM, _exit_on_signal)


def _exit_on_signal(signum: int, _frame: object) -> None:
    logging.getLogger(APP_LOGGER).warning(
        "stopped by signal %d during the download; the next start resumes it", signum
    )
    raise SystemExit(128 + signum)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from inference_server.api import create_app

    if args.command == "openapi":
        # Defaults only, so the committed docs don't depend on anyone's environment.
        placeholder = Settings.model_construct(api_key=SecretStr("x" * MIN_API_KEY_LENGTH))
        print(json.dumps(create_app(placeholder).openapi(), indent=2))
        return 0
    if args.command == "evaluate":
        return _evaluate(args)

    try:
        settings = load_settings(args.env_file, args.model_dir)
    except ValidationError as exc:
        print(f"error: {_settings_error(exc, args.env_file)}", file=sys.stderr)
        return 1

    configure_logging(settings.log_level)
    download = args.command == "fetch" or args.fetch
    if download:
        _stop_on_sigterm()
    try:
        if settings.follows_assignment:
            model_dir = resolve_version(settings, download)
            settings = settings.model_copy(update={"model_dir": model_dir})
        elif download:
            fetch_model(settings)
    except DownloadError as exc:
        print(f"error: download failed: {exc}", file=sys.stderr)
        return exc.exit_code
    if args.command == "fetch":
        return 0

    try:
        load_manifest(settings.model_dir)  # fail here with a clear message, not in uvicorn
    except ModelFolderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    uvicorn.run(
        create_app(settings),
        host=args.host,
        port=args.port,
        log_config=log_config(settings.log_level),
    )
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    """Needs no settings: it runs on our side, against folders and a dataset file."""
    try:
        examples = load_dataset(args.dataset)
        candidate = load_classifier(args.model_dir)
        reference = load_classifier(args.baseline_dir) if args.baseline_dir else None
    except (DatasetError, ModelFolderError, ModelLoadError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    labels = ", ".join(labels_of(examples))
    print(f"dataset {args.dataset}: {len(examples)} examples, labels {labels}\n")
    result = evaluate(candidate, examples)
    print(report(result))
    baseline = None
    if reference is not None:
        baseline = evaluate(reference, examples)
        print("\nbaseline " + report(baseline))
    reasons = failures(result, baseline, args.min_accuracy)
    if reasons:
        print(f"\nFAILED, don't assign {result.name}:")
        print("\n".join(f"  {reason}" for reason in reasons))
        return EXIT_FAILED
    print(f"\nPASSED: {result.name} can be assigned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
