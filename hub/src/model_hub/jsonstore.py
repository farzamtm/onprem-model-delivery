"""A small JSON file that the hub reads while serving and the CLI changes.

The tokens file and the Assigned Versions file work the same way:

- **Re-read on change:** the file is parsed again only when its size or modification
  time changes, so `model-hub token …` or `model-hub assign …` takes effect without
  restarting the hub.
- **Strict for the CLI and startup:** a broken or unreadable file is an error, so the
  CLI never writes back over it (that would lose every entry).
- **Lenient while serving:** the hub keeps what it read before and logs the problem
  once, instead of failing every request until someone fixes the file.
- **One writer at a time:** changes run under an exclusive lock file, so two CLI runs
  can't lose each other's update; the write itself is atomic and readable only by the
  file's owner (mode 0600).
"""

import fcntl
import logging
import os
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, ValidationError

logger = logging.getLogger("model_hub")


class InvalidFileError(ValueError):
    """The file isn't valid JSON or doesn't match the expected format."""


class JsonFileStore[F: BaseModel]:
    """One pydantic model `F`, kept in a JSON file at `path`."""

    def __init__(self, path: Path, model: type[F], what: str, error: type[InvalidFileError]):
        self.path = path
        self._model = model
        self._what = what  # e.g. "tokens file", used in messages
        self._error = error
        self._lock = threading.Lock()
        self._data: F = model()
        self._stamp: tuple[int, int] | None = None
        self._broken_stamp: tuple[int, int] | None = None

    def read(self, strict: bool) -> F:
        """The file's content, re-read only when it has changed. See the module doc."""
        with self._lock:
            try:
                stat = self.path.stat()
            except FileNotFoundError:
                self._data, self._stamp = self._model(), None
                return self._data
            except OSError as exc:  # e.g. the folder became unreadable for the hub's user
                return self._keep_or_raise(None, exc, strict)
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp == self._stamp:
                return self._data
            try:
                data = self._model.model_validate_json(self.path.read_bytes())
            except ValidationError as exc:
                problem = self._error(
                    f"the {self._what} {self.path} is invalid ({exc.error_count()} "
                    f"error(s), first: {exc.errors()[0]['msg']}); fix or restore it"
                )
                return self._keep_or_raise(stamp, problem, strict, cause=exc)
            except OSError as exc:  # e.g. rewritten with an owner or mode the hub can't read
                return self._keep_or_raise(stamp, exc, strict)
            self._data, self._stamp = data, stamp
            return data

    def _keep_or_raise(
        self,
        stamp: tuple[int, int] | None,
        problem: Exception,
        strict: bool,
        cause: Exception | None = None,
    ) -> F:
        if strict:
            raise problem from cause
        if stamp is None or stamp != self._broken_stamp:
            self._broken_stamp = stamp
            logger.error("%s; keeping what was read before", _describe(problem, self.path))
        return self._data

    @contextmanager
    def changing(self) -> Iterator[F]:
        """Read strictly under an exclusive lock; call `write()` before leaving to change it.

        The lock file sits next to the data file, so other processes using the same
        file (another `model-hub` command) wait instead of overwriting each other.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f".{self.path.name}.lock")
        with lock_path.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield self.read(strict=True)

    def write(self, data: F) -> None:
        """Write atomically, readable only by the owner. Call inside `changing()`."""
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(data.model_dump_json(indent=2))
        os.replace(tmp, self.path)


def _describe(problem: Exception, path: Path) -> str:
    if isinstance(problem, OSError):
        return f"cannot read {problem.filename or path}: {problem.strerror or problem}"
    return str(problem)
