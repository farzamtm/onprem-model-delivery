"""Assigned Versions: which Model Version each customer's Inference Servers should serve.

Inference Servers poll the Model Hub for their customer's Assigned Version and switch
to it when it changes. Rolling back means assigning the old Model Version again, so
there is one assignment per customer and model, and assigning replaces it
(docs/adr/0005-model-hub-assigns-model-versions.md).

The file sits next to the tokens and is handled by jsonstore.py: re-read when it
changes (no restart after `model-hub assign`), strict for the CLI, lenient while
serving, one writer at a time.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, model_validator

from model_hub.jsonstore import InvalidFileError, JsonFileStore
from model_hub.names import ModelVersion, validate_model_name, validate_name, validate_version


def _validate_customer(value: str) -> str:
    return validate_name(value, "customer")


class AssignmentNotFoundError(Exception):
    pass


class InvalidAssignmentsFileError(InvalidFileError):
    """The assignments file isn't valid JSON or doesn't match the expected format."""


class Assignment(BaseModel):
    """One record that sets a customer's Assigned Version of a model (GLOSSARY.md)."""

    customer: Annotated[str, AfterValidator(_validate_customer)]
    model: Annotated[str, AfterValidator(validate_model_name)]
    version: Annotated[str, AfterValidator(validate_version)]
    assigned_at: datetime

    def is_for(self, customer: str, model: str) -> bool:
        return (self.customer, self.model) == (customer, model)


class _AssignmentFile(BaseModel):
    assignments: list[Assignment] = []

    @model_validator(mode="after")
    def _one_per_customer_and_model(self) -> Self:
        """A hand edit could add a second entry; which one counts would be a guess."""
        seen: set[tuple[str, str]] = set()
        for a in self.assignments:
            if (a.customer, a.model) in seen:
                raise ValueError(f"{a.customer}/{a.model} is assigned more than once")
            seen.add((a.customer, a.model))
        return self


class AssignmentStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = JsonFileStore(
            path, _AssignmentFile, "assignments file", InvalidAssignmentsFileError
        )

    def records(self) -> list[Assignment]:
        """All assignments, read strictly (CLI and startup): a broken file is an error."""
        return list(self._file.read(strict=True).assignments)

    def get(self, customer: str, model: str) -> Assignment | None:
        """The customer's Assigned Version of a model, or None.

        Lenient, for serving: a broken or unreadable file keeps the assignments read
        before, so Inference Servers keep getting an answer (logged once).
        """
        current = self._file.read(strict=False).assignments
        return next((a for a in current if a.is_for(customer, model)), None)

    def assign(
        self, customer: str, model_version: ModelVersion
    ) -> tuple[Assignment, Assignment | None]:
        """Assign a Model Version, replacing the previous one. Returns (new, previous)."""
        model = model_version.model
        new = Assignment(
            customer=_validate_customer(customer),  # a clear error before pydantic's
            model=model,
            version=model_version.version,
            assigned_at=datetime.now(UTC),
        )
        with self._file.changing() as current:
            previous = next((a for a in current.assignments if a.is_for(customer, model)), None)
            others = [a for a in current.assignments if not a.is_for(customer, model)]
            self._file.write(_AssignmentFile(assignments=[*others, new]))
        return new, previous

    def unassign(self, customer: str, model: str) -> Assignment:
        with self._file.changing() as current:
            previous = next((a for a in current.assignments if a.is_for(customer, model)), None)
            if previous is None:
                raise AssignmentNotFoundError(
                    f"no Model Version of {model} is assigned to {customer}"
                )
            others = [a for a in current.assignments if not a.is_for(customer, model)]
            self._file.write(_AssignmentFile(assignments=others))
        return previous


def dump_assignments(records: list[Assignment]) -> str:
    """Assignments as JSON for display."""
    return json.dumps([r.model_dump(mode="json") for r in records], indent=2)
