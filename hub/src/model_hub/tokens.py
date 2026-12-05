"""Customer Tokens, stored hashed in a JSON file.

Tokens are 256-bit random strings, so a plain sha256 is enough to store them
safely (slow password hashes exist for guessable human passwords, which these
are not). The plain token is shown once when created and never stored.

The file is handled by jsonstore.py: re-read when it changes on disk (adding or
revoking a token takes effect without restarting the hub), strict for the CLI,
lenient while serving, one writer at a time.
"""

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from model_hub.jsonstore import InvalidFileError, JsonFileStore
from model_hub.names import Sha256Hex, validate_model_name, validate_name

TOKEN_PREFIX = "mht_"  # noqa: S105 - public prefix, not a secret
ALL_MODELS = "*"


class TokenNotFoundError(Exception):
    pass


class InvalidTokensFileError(InvalidFileError):
    """The tokens file isn't valid JSON or doesn't match the expected format."""


class TokenRecord(BaseModel):
    id: str
    customer: str
    sha256: Sha256Hex
    models: list[str]
    created_at: datetime
    revoked_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def allows(self, model: str) -> bool:
        return ALL_MODELS in self.models or model in self.models


class _TokenFile(BaseModel):
    tokens: list[TokenRecord] = []


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = JsonFileStore(path, _TokenFile, "tokens file", InvalidTokensFileError)

    def records(self) -> list[TokenRecord]:
        """All records, read strictly (CLI and startup): a broken file is an error."""
        return list(self._file.read(strict=True).tokens)

    def add(self, customer: str, models: list[str]) -> tuple[TokenRecord, str]:
        """Create a token. Returns the record and the plain token (shown only once)."""
        validate_name(customer, "customer")
        if not models:
            raise ValueError("a token needs at least one model (or '*' for all)")
        for model in models:
            if model != ALL_MODELS:
                validate_model_name(model)

        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        record = TokenRecord(
            id="tok_" + secrets.token_hex(4),
            customer=customer,
            sha256=hash_token(token),
            models=models,
            created_at=datetime.now(UTC),
        )
        with self._file.changing() as current:
            self._file.write(_TokenFile(tokens=[*current.tokens, record]))
        return record, token

    def revoke(self, token_id: str) -> TokenRecord:
        with self._file.changing() as current:
            records = current.tokens
            for i, record in enumerate(records):
                if record.id == token_id:
                    revoked = record.model_copy(update={"revoked_at": datetime.now(UTC)})
                    self._file.write(_TokenFile(tokens=[*records[:i], revoked, *records[i + 1 :]]))
                    return revoked
        raise TokenNotFoundError(token_id)

    def authenticate(self, token: str) -> TokenRecord | None:
        """Return the active record for a plain token, or None.

        Compares against every record in constant time, so response timing
        does not reveal how close a guess was.
        """
        digest = hash_token(token)
        match = None
        # Lenient: while serving, a broken file keeps the tokens read before (jsonstore.py).
        for record in self._file.read(strict=False).tokens:
            if hmac.compare_digest(record.sha256, digest):
                match = record
        return match if match is not None and match.active else None


def dump_records(records: list[TokenRecord]) -> str:
    """Records as JSON for display, without the hashes."""
    return json.dumps([r.model_dump(mode="json", exclude={"sha256"}) for r in records], indent=2)
