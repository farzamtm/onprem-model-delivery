import hashlib
import logging
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from model_hub.api import create_app
from model_hub.assignments import AssignmentStore
from model_hub.config import Settings
from model_hub.names import ModelVersion
from model_hub.storage import LocalStorage
from model_hub.tokens import TokenStore
from tests.conftest import WEIGHTS

FILE_URL = "/v1/models/demo-model/v1/files/model.safetensors"


@pytest.fixture
def tokens(tmp_path: Path) -> TokenStore:
    return TokenStore(tmp_path / "tokens.json")


@pytest.fixture
def assignments(tmp_path: Path) -> AssignmentStore:
    return AssignmentStore(tmp_path / "assignments.json")


@pytest.fixture
def client(published: LocalStorage, tokens: TokenStore, assignments: AssignmentStore) -> TestClient:
    settings = Settings(
        storage_dir=published.root,
        tokens_file=tokens.path,
        assignments_file=assignments.path,
        chunk_size=1000,
        api_docs=True,
    )
    return TestClient(create_app(settings))


@pytest.fixture
def auth(tokens: TokenStore) -> dict[str, str]:
    """A token for demo-model only."""
    _, token = tokens.add("acme", ["demo-model"])
    return {"Authorization": f"Bearer {token}"}


def test_health_needs_no_token(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_default_settings_come_from_environment(
    monkeypatch: pytest.MonkeyPatch, published: LocalStorage, tokens: TokenStore
) -> None:
    monkeypatch.setenv("MODEL_HUB_STORAGE_DIR", str(published.root))
    monkeypatch.setenv("MODEL_HUB_TOKENS_FILE", str(tokens.path))
    _, token = tokens.add("acme", ["*"])

    client = TestClient(create_app())
    response = client.get("/v1/models", headers={"Authorization": f"Bearer {token}"})

    assert response.json() == {"models": ["demo-model", "other-model"]}


# --- Authentication -------------------------------------------------------------

PROTECTED = [
    "/v1/models",
    "/v1/models/demo-model/versions",
    "/v1/models/demo-model/v1/manifest",
    "/v1/models/demo-model/assigned",
    FILE_URL,
]


@pytest.mark.parametrize("url", PROTECTED)
def test_missing_token_is_rejected(
    client: TestClient, url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="model_hub"):
        response = client.get(url)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert "missing token" in caplog.text


@pytest.mark.parametrize("url", PROTECTED)
def test_wrong_token_is_rejected(
    client: TestClient, url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="model_hub"):
        response = client.get(url, headers={"Authorization": "Bearer mht_wrong"})
    assert response.status_code == 401
    assert "rejected token" in caplog.text


def test_non_bearer_scheme_is_rejected(client: TestClient) -> None:
    response = client.get("/v1/models", headers={"Authorization": "Basic dXNlcjpwYXNz"})
    assert response.status_code == 401


def test_revoked_token_is_rejected_without_restart(
    client: TestClient, tokens: TokenStore, auth: dict[str, str]
) -> None:
    assert client.get("/v1/models", headers=auth).status_code == 200

    record = tokens.records()[0]
    TokenStore(tokens.path).revoke(record.id)  # e.g. the CLI in another process

    assert client.get("/v1/models", headers=auth).status_code == 401


@pytest.mark.parametrize(
    "url",
    [
        "/v1/models/other-model/versions",
        "/v1/models/other-model/v1/manifest",
        "/v1/models/other-model/v1/files/model.safetensors",
        "/v1/models/other-model/assigned",
        "/v1/models/does-not-exist/versions",  # 403 too, so model names don't leak
    ],
)
def test_model_outside_token_scope_is_forbidden(
    client: TestClient, auth: dict[str, str], url: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="model_hub"):
        response = client.get(url, headers=auth)
    assert response.status_code == 403
    assert "forbidden customer=acme" in caplog.text


# --- Listing ----------------------------------------------------------------------


def test_list_models_shows_only_allowed(client: TestClient, auth: dict[str, str]) -> None:
    assert client.get("/v1/models", headers=auth).json() == {"models": ["demo-model"]}


def test_list_versions(client: TestClient, auth: dict[str, str]) -> None:
    response = client.get("/v1/models/demo-model/versions", headers=auth)
    assert response.json() == {"model": "demo-model", "versions": ["v1", "v2"]}


def test_list_versions_unknown_model(client: TestClient, tokens: TokenStore) -> None:
    _, token = tokens.add("internal", ["*"])
    response = client.get(
        "/v1/models/does-not-exist/versions", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 404


def test_old_manifest_listing_manifest_json_is_still_served(
    client: TestClient, auth: dict[str, str], published: LocalStorage
) -> None:
    """A Model Version published before the manifest.json rule keeps working (no 500)."""
    import json

    path = published.root / "demo-model" / "v1" / "manifest.json"
    stored = json.loads(path.read_text())
    stored["files"].append({"path": "manifest.json", "size": 9, "sha256": "0" * 64})
    path.write_text(json.dumps(stored))

    response = client.get("/v1/models/demo-model/v1/manifest", headers=auth)

    assert response.status_code == 200
    assert "manifest.json" not in [f["path"] for f in response.json()["files"]]
    weights = client.get("/v1/models/demo-model/v1/files/model.safetensors", headers=auth)
    assert weights.status_code == 200


def test_manifest(client: TestClient, auth: dict[str, str]) -> None:
    body = client.get("/v1/models/demo-model/v1/manifest", headers=auth).json()

    assert body["model"] == "demo-model"
    assert body["version"] == "v1"
    weights = next(f for f in body["files"] if f["path"] == "model.safetensors")
    assert weights == {
        "path": "model.safetensors",
        "size": len(WEIGHTS),
        "sha256": hashlib.sha256(WEIGHTS).hexdigest(),
    }


@pytest.mark.parametrize(
    "url",
    [
        "/v1/models/demo-model/v9/manifest",
        "/v1/models/demo-model/..%2Fother-model/manifest",
        "/v1/models/demo-model/.hidden/manifest",
    ],
)
def test_manifest_not_found(client: TestClient, auth: dict[str, str], url: str) -> None:
    assert client.get(url, headers=auth).status_code == 404


# --- Downloads ----------------------------------------------------------------------


def test_download_full_file(
    client: TestClient, auth: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="model_hub"):
        response = client.get(FILE_URL, headers=auth)

    assert response.status_code == 200
    assert response.content == WEIGHTS
    digest = hashlib.sha256(WEIGHTS).hexdigest()
    assert response.headers["X-Checksum-Sha256"] == digest
    assert response.headers["ETag"] == f'"{digest}"'
    assert response.headers["Accept-Ranges"] == "bytes"
    assert response.headers["Content-Length"] == str(len(WEIGHTS))
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert "Location" not in response.headers  # always streamed, never redirected
    assert "download customer=acme" in caplog.text
    assert "file=model.safetensors" in caplog.text


def test_download_nested_file(client: TestClient, auth: dict[str, str]) -> None:
    response = client.get("/v1/models/demo-model/v1/files/tokenizer/vocab.txt", headers=auth)
    assert response.content == b"hello\nworld\n"


def test_resume_download_with_range(client: TestClient, auth: dict[str, str]) -> None:
    first = client.get(FILE_URL, headers={**auth, "Range": "bytes=0-4095"})
    rest = client.get(FILE_URL, headers={**auth, "Range": "bytes=4096-"})

    assert first.status_code == rest.status_code == 206
    assert first.headers["Content-Range"] == f"bytes 0-4095/{len(WEIGHTS)}"
    assert first.headers["Content-Length"] == "4096"
    assert rest.headers["Content-Range"] == f"bytes 4096-{len(WEIGHTS) - 1}/{len(WEIGHTS)}"
    assert first.content + rest.content == WEIGHTS


def test_unsatisfiable_range(client: TestClient, auth: dict[str, str]) -> None:
    response = client.get(FILE_URL, headers={**auth, "Range": f"bytes={len(WEIGHTS)}-"})
    assert response.status_code == 416
    assert response.headers["Content-Range"] == f"bytes */{len(WEIGHTS)}"


def test_head_returns_size_and_checksum_without_body(
    client: TestClient, auth: dict[str, str]
) -> None:
    response = client.head(FILE_URL, headers=auth)
    assert response.status_code == 200
    assert response.headers["Content-Length"] == str(len(WEIGHTS))
    assert response.headers["X-Checksum-Sha256"] == hashlib.sha256(WEIGHTS).hexdigest()
    assert response.content == b""

    partial = client.head(FILE_URL, headers={**auth, "Range": "bytes=0-9"})
    assert partial.status_code == 206
    assert partial.headers["Content-Length"] == "10"


@pytest.mark.parametrize(
    "path",
    [
        "manifest.json",  # exists on disk but isn't a listed model file
        "missing.bin",
        "../v2/model.safetensors",
        "..%2F..%2F..%2Ftokens.json",
        ".cache/ignored.lock",
    ],
)
def test_only_manifest_files_can_be_downloaded(
    client: TestClient, auth: dict[str, str], path: str
) -> None:
    response = client.get(f"/v1/models/demo-model/v1/files/{path}", headers=auth)
    assert response.status_code == 404


def test_api_reports_package_version(client: TestClient) -> None:
    """The version comes from the package metadata that the release workflow bumps."""
    from importlib.metadata import version

    assert client.get("/openapi.json").json()["info"]["version"] == version("model-hub")


def test_unreadable_tokens_file_fails_at_startup(
    published: LocalStorage, tokens: TokenStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E.g. the container runs as a different user than the file's owner (Linux, mode 0600)."""
    tokens.add("acme", ["*"])

    def deny(_self: TokenStore) -> list[object]:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(TokenStore, "records", deny)
    settings = Settings(storage_dir=published.root, tokens_file=tokens.path)
    with pytest.raises(RuntimeError, match="HUB_UID"):
        create_app(settings)


def test_audit_log_reaches_stdout_without_any_logging_setup(
    published: LocalStorage,
    tokens: TokenStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Via `uvicorn --factory ...` nothing configures logging; downloads must still be logged."""
    hub_logger = logging.getLogger("model_hub")
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    monkeypatch.setattr(hub_logger, "handlers", [])
    monkeypatch.setattr(hub_logger, "level", logging.NOTSET)
    _, token = tokens.add("acme", ["demo-model"])

    client = TestClient(create_app(Settings(storage_dir=published.root, tokens_file=tokens.path)))
    create_app(Settings(storage_dir=published.root, tokens_file=tokens.path))  # no 2nd handler
    client.get(FILE_URL, headers={"Authorization": f"Bearer {token}"})

    assert len(hub_logger.handlers) == 1
    out = capsys.readouterr().out
    assert out.count(" download customer=acme") == 1
    assert out.count(" download finished customer=acme") == 1
    assert "Z INFO model_hub request_id=" in out  # UTC timestamp and request id


def test_api_docs_are_off_by_default(published: LocalStorage, tokens: TokenStore) -> None:
    client = TestClient(create_app(Settings(storage_dir=published.root, tokens_file=tokens.path)))
    for url in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(url).status_code == 404
    assert client.get("/health").status_code == 200


def test_api_docs_can_be_turned_on(client: TestClient) -> None:
    assert "swagger-ui" in client.get("/docs").text
    assert "redoc" in client.get("/redoc").text
    spec = client.get("/openapi.json").json()
    assert "HTTPBearer" in spec["components"]["securitySchemes"]


# --- Logging and error handling --------------------------------------------------------


def test_finished_download_is_logged_with_bytes(
    client: TestClient, auth: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="model_hub"):
        client.get(FILE_URL, headers=auth)
    assert "download finished customer=acme token=" in caplog.text
    assert f"file=model.safetensors bytes_sent={len(WEIGHTS)} seconds=" in caplog.text


def test_aborted_and_failed_downloads_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    import asyncio

    from model_hub.api import _audited

    def file_chunks(*chunks: bytes) -> Iterator[bytes]:
        yield from chunks

    async def abort_after_first_chunk() -> bool:
        source = file_chunks(b"abc", b"def")
        transfer = _audited(source, "file=w")
        await anext(transfer)
        await transfer.aclose()  # what a client disconnect leads to
        return source.gi_frame is None  # the file's generator was closed too

    def unreadable() -> Iterator[bytes]:
        yield b"ab"
        raise OSError(5, "Input/output error")

    def unexplained() -> Iterator[bytes]:
        raise OSError("disk gone")
        yield b""  # pragma: no cover

    async def drain(chunks: Iterator[bytes], what: str) -> None:
        async for _ in _audited(chunks, what):
            pass

    with caplog.at_level(logging.INFO, logger="model_hub"):
        assert asyncio.run(abort_after_first_chunk())
        with pytest.raises(OSError, match="Input/output"):
            asyncio.run(drain(unreadable(), "file=x"))
        with pytest.raises(OSError):
            asyncio.run(drain(unexplained(), "file=y"))
        asyncio.run(drain(iter([b"a"]), "file=z"))  # an iterator without close()

    assert "download aborted file=w bytes_sent=3" in caplog.text
    assert "download failed error='Input/output error' file=x bytes_sent=2" in caplog.text
    assert "download failed error=OSError('disk gone') file=y bytes_sent=0" in caplog.text
    assert "download finished file=z bytes_sent=1" in caplog.text


def test_closing_a_generator_still_reading_is_skipped() -> None:
    from model_hub.api import _close

    class Busy:
        def close(self) -> None:
            raise ValueError("generator already executing")

    _close(Busy())  # type: ignore[arg-type]  # no exception


def test_rejected_path_is_escaped_in_the_log(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="model_hub"):
        client.get("/v1/models/x customer=evil/v1/manifest")
    assert "path='/v1/models/x customer=evil/v1/manifest'" in caplog.text


def test_every_response_carries_a_request_id(client: TestClient) -> None:
    assert len(client.get("/health").headers["x-request-id"]) == 32
    echoed = client.get("/health", headers={"X-Request-ID": "case-7"})
    assert echoed.headers["x-request-id"] == "case-7"


def test_broken_tokens_file_keeps_the_last_good_tokens(
    client: TestClient, auth: dict[str, str], tokens: TokenStore, caplog: pytest.LogCaptureFixture
) -> None:
    assert client.get("/v1/models", headers=auth).status_code == 200
    tokens.path.write_text("{ broken json")

    with caplog.at_level(logging.ERROR, logger="model_hub"):
        first = client.get("/v1/models", headers=auth)
        second = client.get("/v1/models", headers=auth)

    assert (first.status_code, second.status_code) == (200, 200)
    assert caplog.text.count("is invalid") == 1  # logged once, not per request
    assert "keeping what was read before" in caplog.text


def test_broken_tokens_file_stops_startup(published: LocalStorage, tmp_path: Path) -> None:
    broken = tmp_path / "tokens.json"
    broken.write_text('{"tokens": [{"id": 1}]}')
    with pytest.raises(RuntimeError, match=r"tokens file .* is invalid \(\d+ error\(s\), first:"):
        create_app(Settings(storage_dir=published.root, tokens_file=broken))


# --- Assigned Versions ------------------------------------------------------------------

ASSIGNED_URL = "/v1/models/demo-model/assigned"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_assigned_version_depends_on_the_customer(
    client: TestClient,
    tokens: TokenStore,
    assignments: AssignmentStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, acme = tokens.add("acme", ["demo-model"])
    _, globex = tokens.add("globex", ["*"])
    _, initech = tokens.add("initech", ["demo-model"])
    acme_assignment, _ = assignments.assign("acme", ModelVersion("demo-model", "v1"))
    assignments.assign("globex", ModelVersion("demo-model", "v2"))

    with caplog.at_level(logging.INFO, logger="model_hub"):
        by_customer = {
            name: client.get(ASSIGNED_URL, headers=_bearer(token))
            for name, token in [("acme", acme), ("globex", globex), ("initech", initech)]
        }

    assert {r.status_code for r in by_customer.values()} == {200}
    acme_body = by_customer["acme"].json()
    assert acme_body["model"] == "demo-model"
    assert acme_body["version"] == "v1"
    assert datetime.fromisoformat(acme_body["assigned_at"]) == acme_assignment.assigned_at
    assert by_customer["globex"].json()["version"] == "v2"
    assert by_customer["initech"].json() == {
        "model": "demo-model",
        "version": None,
        "assigned_at": None,
    }
    assert "assignment customer=acme token=tok_" in caplog.text
    assert "model=demo-model version=v1" in caplog.text
    assert "assignment customer=initech" in caplog.text
    assert "model=demo-model version=none" in caplog.text


def test_reassigning_takes_effect_without_restart(
    client: TestClient, auth: dict[str, str], assignments: AssignmentStore
) -> None:
    assert client.get(ASSIGNED_URL, headers=auth).json()["version"] is None

    AssignmentStore(assignments.path).assign(
        "acme", ModelVersion("demo-model", "v2")
    )  # e.g. the CLI
    assert client.get(ASSIGNED_URL, headers=auth).json()["version"] == "v2"


@pytest.mark.parametrize("model", ["..%2E", ".hidden", "bad%20name"])
def test_assigned_with_invalid_model_name_is_not_found(
    client: TestClient, tokens: TokenStore, model: str
) -> None:
    _, token = tokens.add("internal", ["*"])
    response = client.get(f"/v1/models/{model}/assigned", headers=_bearer(token))
    assert response.status_code == 404


def test_broken_assignments_file_keeps_the_last_good_assignments(
    client: TestClient,
    auth: dict[str, str],
    assignments: AssignmentStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assignments.assign("acme", ModelVersion("demo-model", "v1"))
    assert client.get(ASSIGNED_URL, headers=auth).json()["version"] == "v1"
    assignments.path.write_text("{ broken json")

    with caplog.at_level(logging.ERROR, logger="model_hub"):
        first = client.get(ASSIGNED_URL, headers=auth)
        second = client.get(ASSIGNED_URL, headers=auth)

    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["version"] == "v1"
    assert caplog.text.count("is invalid") == 1
    assert "keeping what was read before" in caplog.text


def test_broken_assignments_file_stops_startup(
    published: LocalStorage, tokens: TokenStore, tmp_path: Path
) -> None:
    broken = tmp_path / "broken-assignments.json"
    broken.write_text('{"assignments": [{"customer": 1}]}')
    settings = Settings(
        storage_dir=published.root, tokens_file=tokens.path, assignments_file=broken
    )
    with pytest.raises(RuntimeError, match=r"assignments file .* is invalid \(\d+ error\(s\)"):
        create_app(settings)


def test_unreadable_assignments_file_fails_at_startup(
    published: LocalStorage, tokens: TokenStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(_self: AssignmentStore) -> list[object]:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(AssignmentStore, "records", deny)
    settings = Settings(storage_dir=published.root, tokens_file=tokens.path)
    with pytest.raises(RuntimeError, match=r"cannot read the assignments file .*HUB_UID"):
        create_app(settings)


def test_assigned_for_an_unpublished_model_is_404(client: TestClient, tokens: TokenStore) -> None:
    _, token = tokens.add("internal", ["*"])  # may use any model name
    response = client.get(
        "/v1/models/demo-modle/assigned", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 404  # a typo must not look like "nothing assigned"
