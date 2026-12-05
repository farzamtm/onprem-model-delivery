import logging
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import anyio.to_thread
import pytest
from fastapi.testclient import TestClient

from inference_server.api import create_app, retry_after_seconds
from inference_server.config import Settings
from inference_server.generator import PromptTooLongError
from inference_server.manifest import ModelFolderError
from inference_server.updater import resolve_version
from tests.conftest import API_KEY, AUTH, FakeClassifier, FakeGenerator, publish, wait_loaded
from tests.fake_hub import HUB_TOKEN, HUB_URL, FakeHub

PROTECTED = [("GET", "/v1/model"), ("POST", "/v1/model/classifier")]
BODY = {"texts": ["the match ended 2:1"], "labels": ["sports", "cooking"]}


def _settings(model_dir: Path, **overrides: object) -> Settings:
    return Settings(api_key=API_KEY, model_dir=model_dir, **overrides)  # type: ignore[arg-type]


def _ready_client(app) -> Iterator[TestClient]:
    with TestClient(app) as client:
        assert wait_loaded(app.state.active.slot).value == "ready"
        yield client


@pytest.fixture
def client(fake_model_dir: Path) -> Iterator[TestClient]:
    yield from _ready_client(create_app(_settings(fake_model_dir), loader=FakeClassifier))


@pytest.fixture
def loading_client(fake_model_dir: Path, blocked_loader) -> Iterator[TestClient]:
    loader, _release = blocked_loader
    with TestClient(create_app(_settings(fake_model_dir), loader=loader)) as client:
        yield client


# --- Status -----------------------------------------------------------------------


def test_health_needs_no_key(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_ready_needs_no_key(client: TestClient) -> None:
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "model": "demo-model",
        "version": "v1",
        "task": "classify",
    }


def test_not_ready_while_loading(loading_client: TestClient) -> None:
    assert loading_client.get("/health").status_code == 200
    response = loading_client.get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "loading"


def test_classify_waits_for_model(loading_client: TestClient) -> None:
    response = loading_client.post("/v1/model/classifier", json=BODY, headers=AUTH)
    assert response.status_code == 503
    assert response.json() == {"detail": "model is loading"}


def test_failed_load_stops_the_server_and_is_never_ready(fake_model_dir: Path) -> None:
    def broken(_model_dir: Path) -> FakeClassifier:
        raise OSError("weights unreadable")

    stopped = threading.Event()
    app = create_app(_settings(fake_model_dir), loader=broken, on_load_failure=stopped.set)
    with TestClient(app) as client:
        assert stopped.wait(5)
        assert client.get("/ready").json()["status"] == "failed"
        response = client.post("/v1/model/classifier", json=BODY, headers=AUTH)
        assert response.status_code == 503
        assert response.json() == {"detail": "model is failed"}


def test_startup_fails_on_broken_model_folder(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), loader=FakeClassifier)
    with pytest.raises(ModelFolderError), TestClient(app):
        pass  # pragma: no cover


def test_settings_default_to_environment(
    monkeypatch: pytest.MonkeyPatch, fake_model_dir: Path
) -> None:
    monkeypatch.setenv("INFERENCE_API_KEY", API_KEY)
    monkeypatch.setenv("INFERENCE_MODEL_DIR", str(fake_model_dir))
    for client in _ready_client(create_app(loader=FakeClassifier)):
        assert client.get("/v1/model", headers=AUTH).json()["model"] == "demo-model"


# --- API key ----------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-key"},
        {"Authorization": f"Bearer {API_KEY}x"},
        {"Authorization": f"Basic {API_KEY}"},
    ],
    ids=["missing", "wrong", "longer", "not-bearer"],
)
def test_protected_endpoints_need_the_key(
    client: TestClient, method: str, path: str, headers: dict[str, str]
) -> None:
    response = client.request(method, path, json=BODY, headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_rejected_requests_are_logged_without_the_key(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="inference_server"):
        client.get("/v1/model", headers={"Authorization": "Bearer guess-123"})
    assert "rejected request client=testclient path=/v1/model" in caplog.text
    assert "guess-123" not in caplog.text


# --- Model info -------------------------------------------------------------------


def test_model_info(client: TestClient, fake_model_dir: Path) -> None:
    response = client.get("/v1/model", headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {
        "model": "demo-model",
        "version": "v1",
        "created_at": "2026-12-01T12:00:00Z",
        "files": 2,
        "total_bytes": 66,
        "status": "ready",
        "task": "classify",
    }


# --- Generate (a language model as the Model Version, Stage 3.5) ---------------------

CHAT = {"messages": [{"role": "user", "content": "please pay the invoice"}]}


@pytest.fixture
def lm_client(fake_model_dir: Path) -> Iterator[TestClient]:
    settings = _settings(fake_model_dir, max_new_tokens=64, max_messages=3, max_message_chars=50)
    yield from _ready_client(create_app(settings, loader=FakeGenerator))


def test_generate(lm_client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    body = {
        "messages": [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "please pay the invoice"},
        ],
        "max_new_tokens": 10,
        "temperature": 0.7,
    }
    with caplog.at_level(logging.INFO, "inference_server"):
        response = lm_client.post("/v1/model/generative", json=body, headers=AUTH)

    assert response.status_code == 200
    assert response.json() == {
        "model": "demo-model",
        "version": "v1",
        "text": "eciovni eht yap esaelp",
        "finish_reason": "stop",
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }
    [(messages, max_new_tokens, temperature)] = lm_client.app.state.active.slot.engine.calls  # type: ignore[attr-defined]
    assert [(m.role, m.content) for m in messages] == [
        ("system", "be brief"),
        ("user", "please pay the invoice"),
    ]
    assert (max_new_tokens, temperature) == (10, 0.7)
    assert (
        "generated model=demo-model version=v1 messages=2 prompt_tokens=7 "
        "completion_tokens=3 finish_reason=stop" in caplog.text
    )
    assert "invoice" not in caplog.text and "eciovni" not in caplog.text  # customer data


def test_generate_defaults_to_greedy_and_the_token_limit(lm_client: TestClient) -> None:
    assert lm_client.post("/v1/model/generative", json=CHAT, headers=AUTH).status_code == 200
    [(_messages, max_new_tokens, temperature)] = lm_client.app.state.active.slot.engine.calls  # type: ignore[attr-defined]
    assert (max_new_tokens, temperature) == (64, 0.0)


@pytest.mark.parametrize(
    "body",
    [
        {"messages": []},
        {"messages": [{"role": "user", "content": ""}]},
        {"messages": [{"role": "user", "content": "x" * 51}]},
        {"messages": [{"role": "user", "content": "hi"}] * 4},
        {"messages": [{"role": "tool", "content": "hi"}]},
        {**CHAT, "max_new_tokens": 65},
        {**CHAT, "max_new_tokens": 0},
        {**CHAT, "temperature": -0.1},
        {**CHAT, "temperature": 2.1},
    ],
)
def test_generate_limits(lm_client: TestClient, body: dict[str, object]) -> None:
    assert lm_client.post("/v1/model/generative", json=body, headers=AUTH).status_code == 422


def test_generate_needs_the_api_key(lm_client: TestClient) -> None:
    assert lm_client.post("/v1/model/generative", json=CHAT).status_code == 401


def test_language_model_refuses_classify(lm_client: TestClient) -> None:
    response = lm_client.post("/v1/model/classifier", json=BODY, headers=AUTH)
    assert response.status_code == 409
    assert response.json() == {
        "detail": "model demo-model/v1 answers /v1/model/generative, not /v1/model/classifier"
    }
    info = lm_client.get("/v1/model", headers=AUTH).json()
    assert info["task"] == "generate"
    assert lm_client.get("/ready").json()["task"] == "generate"


def test_classifier_refuses_generate(client: TestClient) -> None:
    response = client.post("/v1/model/generative", json=CHAT, headers=AUTH)
    assert response.status_code == 409
    assert response.json() == {
        "detail": "model demo-model/v1 answers /v1/model/classifier, not /v1/model/generative"
    }


@pytest.mark.parametrize("old_path", ["/v1/classify", "/v1/generate"])
def test_old_endpoint_paths_are_gone(client: TestClient, old_path: str) -> None:
    # Renamed to /v1/model/classifier and /v1/model/generative in 0.6.0; no aliases.
    assert client.post(old_path, json=BODY, headers=AUTH).status_code == 404


def test_chat_too_long_for_the_model_is_422(fake_model_dir: Path) -> None:
    class Overflowing(FakeGenerator):
        def generate(self, messages, max_new_tokens, temperature):  # type: ignore[no-untyped-def]
            raise PromptTooLongError(120, max_new_tokens, 128)

    for client in _ready_client(create_app(_settings(fake_model_dir), loader=Overflowing)):
        response = client.post(
            "/v1/model/generative", json={**CHAT, "max_new_tokens": 10}, headers=AUTH
        )
    assert response.status_code == 422
    assert response.json() == {
        "detail": "the chat is 120 tokens; with max_new_tokens=10 that exceeds the model's "
        "context of 128 tokens"
    }


def test_task_is_unknown_while_loading(loading_client: TestClient) -> None:
    assert loading_client.get("/ready").json()["task"] is None


# --- Classify ---------------------------------------------------------------------


def test_classify(client: TestClient) -> None:
    body = {"texts": ["a", "b"], "labels": ["sports", "cooking"], "multi_label": True}
    response = client.post("/v1/model/classifier", json=body, headers=AUTH)

    assert response.status_code == 200
    ranked = [{"label": "sports", "score": 1.0}, {"label": "cooking", "score": 0.5}]
    assert response.json() == {
        "model": "demo-model",
        "version": "v1",
        "results": [{"labels": ranked}, {"labels": ranked}],
    }
    assert client.app.state.active.slot.engine.calls == [(["a", "b"], ["sports", "cooking"], True)]


def test_classify_defaults_to_single_label(client: TestClient) -> None:
    client.post("/v1/model/classifier", json=BODY, headers=AUTH)
    assert client.app.state.active.slot.engine.calls[0][2] is False


def test_texts_are_never_logged(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    body = {"texts": ["confidential contract text"], "labels": ["legal"]}
    with caplog.at_level(logging.INFO, logger="inference_server"):
        client.post("/v1/model/classifier", json=body, headers=AUTH)
    assert "classified model=demo-model version=v1 texts=1 labels=1 multi_label=False" in (
        caplog.text
    )
    assert "confidential" not in caplog.text


LIMITS = {"max_texts": 2, "max_text_chars": 10, "max_labels": 2, "max_label_chars": 6}


@pytest.mark.parametrize(
    "body",
    [
        {"texts": [], "labels": ["a"]},
        {"texts": ["a", "b", "c"], "labels": ["a"]},
        {"texts": [""], "labels": ["a"]},
        {"texts": ["x" * 11], "labels": ["a"]},
        {"texts": ["a"], "labels": []},
        {"texts": ["a"], "labels": ["a", "b", "c"]},
        {"texts": ["a"], "labels": [""]},
        {"texts": ["a"], "labels": ["x" * 7]},
        {"texts": ["a"], "labels": ["a", "a"]},
        {"texts": "not a list", "labels": ["a"]},
        {"labels": ["a"]},
    ],
    ids=[
        "no-texts",
        "too-many-texts",
        "empty-text",
        "text-too-long",
        "no-labels",
        "too-many-labels",
        "empty-label",
        "label-too-long",
        "duplicate-labels",
        "texts-not-list",
        "texts-missing",
    ],
)
def test_requests_beyond_limits_are_refused(fake_model_dir: Path, body: dict[str, object]) -> None:
    app = create_app(_settings(fake_model_dir, **LIMITS), loader=FakeClassifier)
    for client in _ready_client(app):
        response = client.post("/v1/model/classifier", json=body, headers=AUTH)
        assert response.status_code == 422
        assert app.state.active.slot.engine.calls == []


def test_requests_at_the_limits_are_accepted(fake_model_dir: Path) -> None:
    app = create_app(_settings(fake_model_dir, **LIMITS), loader=FakeClassifier)
    body = {"texts": ["x" * 10, "y"], "labels": ["x" * 6, "b"]}
    for client in _ready_client(app):
        assert client.post("/v1/model/classifier", json=body, headers=AUTH).status_code == 200


# --- Docs pages -------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_pages_are_off_by_default(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_docs_pages_can_be_switched_on(fake_model_dir: Path) -> None:
    app = create_app(_settings(fake_model_dir, api_docs=True), loader=FakeClassifier)
    for client in _ready_client(app):
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").json()["info"]["title"] == "Inference Server"


def test_every_response_carries_a_request_id(client: TestClient) -> None:
    generated = client.get("/health").headers["x-request-id"]
    assert len(generated) == 32

    assert (
        client.get("/health", headers={"X-Request-ID": "case-4411"}).headers["x-request-id"]
        == "case-4411"
    )
    unsafe = client.get("/health", headers={"X-Request-ID": 'x" injected=1'})
    assert unsafe.headers["x-request-id"] != 'x" injected=1'


# --- Busy model: 503 with Retry-After, status checks keep answering --------------------


def test_busy_model_answers_503_with_retry_after(
    fake_model_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(_settings(fake_model_dir, busy_timeout_seconds=0.05), loader=FakeClassifier)
    for client in _ready_client(app):
        slot = app.state.active.slot
        with slot.classifier(timeout=1):  # another request is using the model
            with caplog.at_level(logging.WARNING, logger="inference_server"):
                busy = client.post("/v1/model/classifier", headers=AUTH, json=BODY)
            health = client.get("/health")
            ready = client.get("/ready")
        after = client.post("/v1/model/classifier", headers=AUTH, json=BODY)

    assert busy.status_code == 503
    assert busy.headers["retry-after"] == "1"
    assert busy.json() == {"detail": "model is busy with other requests, retry later"}
    assert "model busy timeout=" in caplog.text
    assert "path='/v1/model/classifier'" in caplog.text
    assert (health.status_code, ready.status_code) == (200, 200)
    assert after.status_code == 200


def test_retry_after_comes_from_the_wait_limit(fake_model_dir: Path) -> None:
    app = create_app(_settings(fake_model_dir, busy_timeout_seconds=2), loader=FakeClassifier)
    for client in _ready_client(app):
        with app.state.active.slot.use(
            timeout=1, task="classify"
        ):  # another request is using the model
            busy = client.post("/v1/model/classifier", headers=AUTH, json=BODY)
    assert busy.status_code == 503
    assert busy.headers["retry-after"] == "1"


@pytest.mark.parametrize(("timeout", "seconds"), [(0.05, 1), (2, 1), (3, 2), (30, 15)])
def test_retry_after_is_half_the_wait_limit_rounded_up(timeout: float, seconds: int) -> None:
    assert retry_after_seconds(timeout) == seconds


def test_status_and_auth_need_no_worker_thread(fake_model_dir: Path) -> None:
    """The server has one worker thread, and a classify request waiting for the busy
    model holds it: status checks and authenticated metadata requests still answer."""
    app = create_app(_settings(fake_model_dir, busy_timeout_seconds=5), loader=FakeClassifier)

    def one_worker_thread() -> None:
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    def threads_in_use() -> float:
        return anyio.to_thread.current_default_thread_limiter().borrowed_tokens

    classified: list[int] = []
    with TestClient(app) as client:
        assert wait_loaded(app.state.active.slot).value == "ready"
        assert client.portal is not None  # the app's event loop
        client.portal.call(one_worker_thread)

        def classify() -> None:
            classified.append(
                client.post("/v1/model/classifier", headers=AUTH, json=BODY).status_code
            )

        waiting = threading.Thread(target=classify)
        with app.state.active.slot.use(
            timeout=1, task="classify"
        ):  # another request is using the model
            waiting.start()
            time.sleep(0.2)  # let the classify request take the thread and wait
            assert client.portal.call(threads_in_use) == 1
            health = client.get("/health")
            ready = client.get("/ready")
            info = client.get("/v1/model", headers=AUTH)
            unauthorized = client.get("/v1/model")
            # Answered within the wait limit, while classify still holds the thread.
            assert waiting.is_alive()
        waiting.join(5)

    assert (health.status_code, ready.status_code, info.status_code) == (200, 200, 200)
    assert unauthorized.status_code == 401
    assert classified == [200]


# --- Following the Assigned Version: updates without downtime (Stage 3.5) ---------------


def test_pinned_version_runs_no_updater(client: TestClient) -> None:
    assert client.app.state.updater is None  # type: ignore[attr-defined]


def test_switches_to_the_assigned_version_while_answering(tmp_path: Path) -> None:
    hub = FakeHub(publish(tmp_path, "v1"), publish(tmp_path, "v2"))
    hub.assigned = "v1"
    settings = Settings(
        api_key=API_KEY,  # type: ignore[arg-type]
        hub_url=HUB_URL,
        hub_token=HUB_TOKEN,  # type: ignore[arg-type]
        model_name="demo-model",
        models_dir=tmp_path / "volume",
    )
    settings.model_dir = resolve_version(settings, True, hub.transport, lambda _s: None)
    loading_v2, release_v2 = threading.Event(), threading.Event()

    def loader(model_dir: Path) -> FakeClassifier:
        if model_dir.name == "v2":
            loading_v2.set()
            release_v2.wait(5)
        return FakeClassifier(model_dir)

    hub.assigned = "v2"
    app = create_app(settings, loader=loader, hub_transport=hub.transport)
    with TestClient(app) as client:
        assert wait_loaded(app.state.active.slot).value == "ready"
        assert loading_v2.wait(5)  # the updater downloaded v2 and is loading it

        during = [client.post("/v1/model/classifier", json=BODY, headers=AUTH) for _ in range(5)]
        ready_during = client.get("/ready").json()
        release_v2.set()
        deadline = time.monotonic() + 5
        while client.get("/ready").json()["version"] != "v2" and time.monotonic() < deadline:
            time.sleep(0.01)
        after = client.post("/v1/model/classifier", json=BODY, headers=AUTH)
        info = client.get("/v1/model", headers=AUTH).json()

    assert [(r.status_code, r.json()["version"]) for r in during] == [(200, "v1")] * 5
    assert ready_during == {
        "status": "ready",
        "model": "demo-model",
        "version": "v1",
        "task": "classify",
    }
    assert (after.status_code, after.json()["version"]) == (200, "v2")
    assert info["version"] == "v2"
