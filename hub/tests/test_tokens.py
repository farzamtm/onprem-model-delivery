import json
import os
import stat
from pathlib import Path

import pytest

from model_hub.names import InvalidNameError
from model_hub.tokens import (
    TOKEN_PREFIX,
    TokenNotFoundError,
    TokenStore,
    dump_records,
    hash_token,
)


@pytest.fixture
def store(tmp_path: Path) -> TokenStore:
    return TokenStore(tmp_path / "secrets" / "tokens.json")


def test_missing_file_means_no_tokens(store: TokenStore) -> None:
    assert store.records() == []
    assert store.authenticate("mht_anything") is None


def test_add_and_authenticate(store: TokenStore) -> None:
    record, token = store.add("acme", ["demo-model"])

    assert token.startswith(TOKEN_PREFIX)
    assert len(token) > 40
    assert record.customer == "acme"
    assert record.active
    assert store.authenticate(token) == record
    assert store.authenticate(token + "x") is None
    assert store.authenticate("") is None


def test_plain_token_is_never_stored(store: TokenStore) -> None:
    record, token = store.add("acme", ["demo-model"])
    content = store.path.read_text()

    assert token not in content
    assert hash_token(token) == record.sha256
    assert record.sha256 in content


def test_file_is_private(store: TokenStore) -> None:
    store.add("acme", ["demo-model"])
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert sorted(p.name for p in store.path.parent.iterdir()) == [  # no temp files left
        ".tokens.json.lock",
        "tokens.json",
    ]


def test_tokens_are_unique(store: TokenStore) -> None:
    (r1, t1), (r2, t2) = store.add("acme", ["*"]), store.add("acme", ["*"])
    assert t1 != t2
    assert r1.id != r2.id
    assert [r.id for r in store.records()] == [r1.id, r2.id]


def test_model_scope(store: TokenStore) -> None:
    scoped, _ = store.add("acme", ["demo-model"])
    everything, _ = store.add("internal", ["*"])

    assert scoped.allows("demo-model")
    assert not scoped.allows("other-model")
    assert everything.allows("other-model")


def test_revoke_only_affects_that_token(store: TokenStore) -> None:
    acme, acme_token = store.add("acme", ["*"])
    other, other_token = store.add("globex", ["*"])

    revoked = store.revoke(acme.id)

    assert revoked.revoked_at is not None
    assert not revoked.active
    assert store.authenticate(acme_token) is None
    assert store.authenticate(other_token) == other


def test_revoke_unknown_token(store: TokenStore) -> None:
    store.add("acme", ["*"])
    with pytest.raises(TokenNotFoundError):
        store.revoke("tok_missing")


def test_changes_by_another_process_are_picked_up(store: TokenStore) -> None:
    """The running hub sees tokens added or revoked by the CLI without a restart."""
    hub_view = TokenStore(store.path)
    assert hub_view.records() == []

    record, token = store.add("acme", ["*"])
    assert hub_view.authenticate(token) == record

    store.revoke(record.id)
    # Make sure the mtime differs even on filesystems with coarse timestamps.
    st = store.path.stat()
    os.utime(store.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert hub_view.authenticate(token) is None

    store.path.unlink()
    assert hub_view.records() == []


def test_unchanged_file_is_not_reread(store: TokenStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.add("acme", ["*"])
    store.records()

    def fail(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("file was re-read although unchanged")

    monkeypatch.setattr(Path, "read_text", fail)
    assert len(store.records()) == 1


@pytest.mark.parametrize(
    ("customer", "models", "error"),
    [
        ("../acme", ["*"], InvalidNameError),
        ("acme", ["../x"], InvalidNameError),
        ("acme", [], ValueError),
    ],
)
def test_add_validates_input(
    store: TokenStore, customer: str, models: list[str], error: type[Exception]
) -> None:
    with pytest.raises(error):
        store.add(customer, models)
    assert not store.path.exists()


def test_dump_records_hides_hashes(store: TokenStore) -> None:
    record, _ = store.add("acme", ["demo-model"])
    shown = json.loads(dump_records(store.records()))

    assert shown[0]["id"] == record.id
    assert shown[0]["customer"] == "acme"
    assert "sha256" not in shown[0]
