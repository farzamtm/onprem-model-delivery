"""Parsing of the HTTP Range header (RFC 9110, single byte ranges only).

Range support lets a client resume a multi-gigabyte download where it stopped.
Headers we don't support (multiple ranges, other units, bad syntax) are ignored,
which RFC 9110 allows: the client then simply gets the whole file.
"""

import re
from typing import NamedTuple

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class RangeNotSatisfiableError(Exception):
    pass


class ByteRange(NamedTuple):
    """Bytes start..end of a file, both inclusive."""

    start: int
    end: int

    @classmethod
    def whole(cls, size: int) -> "ByteRange":
        return cls(0, size - 1)

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    def content_range(self, size: int) -> str:
        return f"bytes {self.start}-{self.end}/{size}"


def parse_range(header: str | None, size: int) -> ByteRange | None:
    """Return the requested ByteRange if satisfiable, or None for the whole file."""
    if header is None:
        return None
    match = _RANGE_RE.fullmatch(header.strip())
    if match is None:
        return None
    first, last = match.groups()

    if first == "" and last == "":
        return None
    if first == "":  # suffix range: the last N bytes
        length = int(last)
        if length == 0 or size == 0:
            raise RangeNotSatisfiableError
        return ByteRange(max(size - length, 0), size - 1)

    start = int(first)
    if last and int(last) < start:
        return None
    if start >= size:
        raise RangeNotSatisfiableError
    end = int(last) if last else size - 1
    return ByteRange(start, min(end, size - 1))
