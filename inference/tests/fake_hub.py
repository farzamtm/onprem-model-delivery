"""A fake Model Hub for download tests: serves a Model Version over a mock transport.

Behaves like the real hub's file API (Bearer Customer Token, Manifest, files with
Range support, the Assigned Version) and can inject the failures the download step must
survive. Serves one or more Model Versions of one model.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx2

HUB_URL = "https://hub.example.com"
HUB_TOKEN = "customer-token-" + "t" * 32


class FakeHub:
    def __init__(self, model_dir: Path, *more_versions: Path) -> None:
        self.versions: dict[str, tuple[bytes, dict[str, bytes]]] = {}
        for folder in (model_dir, *more_versions):
            raw = (folder / "manifest.json").read_bytes()
            manifest = json.loads(raw)
            self.model = manifest["model"]
            files = {f["path"]: (folder / f["path"]).read_bytes() for f in manifest["files"]}
            self.versions[manifest["version"]] = (raw, files)
        self._first = next(iter(self.versions))
        self.files = self.versions[self._first][1]  # the first version's, to change in tests
        self.assigned: str | None = None  # what GET …/assigned answers
        self.assigned_body: object = None  # answer this JSON instead, if set
        self.requests: list[httpx2.Request] = []
        # Failure injection
        self.statuses: list[int] = []  # answer the next requests with these codes
        self.fail_paths: dict[str, int] = {}  # answer paths containing the key with the code
        self.cut_once: dict[str, int] = {}  # send only the first n bytes, once per file
        self.reset_once: dict[str, int] = {}  # raise a connection error after n bytes, once
        self.corrupt: set[str] = set()  # flip the first byte, every time
        self.corrupt_once: set[str] = set()  # flip the first byte, once
        self.bad_encoding_once: set[str] = set()  # gzip header on a body that isn't gzip
        self.ignore_range = False
        self.redirect_to: str | None = None

    @property
    def manifest_bytes(self) -> bytes:
        """The first version's Manifest; assign to serve another one."""
        return self.versions[self._first][0]

    @manifest_bytes.setter
    def manifest_bytes(self, raw: bytes) -> None:
        self.versions[self._first] = (raw, self.files)

    @property
    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handle)

    def file_requests(self, path: str, version: str = "v1") -> list[httpx2.Request]:
        prefix = f"/v1/models/{self.model}/{version}/files/"
        return [r for r in self.requests if r.url.path == prefix + path]

    def downloads(self) -> list[str]:
        """Paths of the files requested, as '<version>/<path>'."""
        prefix = f"/v1/models/{self.model}/"
        return [
            r.url.path.removeprefix(prefix).replace("/files/", "/")
            for r in self.requests
            if "/files/" in r.url.path
        ]

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.headers.get("authorization") != f"Bearer {HUB_TOKEN}":
            return httpx2.Response(401, json={"detail": "missing or invalid token"})
        if self.redirect_to:
            return httpx2.Response(302, headers={"Location": self.redirect_to})
        if self.statuses:
            return httpx2.Response(self.statuses.pop(0))
        for fragment, code in self.fail_paths.items():
            if fragment in request.url.path:
                return httpx2.Response(code)
        path = request.url.path
        model_prefix = f"/v1/models/{self.model}/"
        if path == model_prefix + "assigned":
            return self._assigned()
        version = path.removeprefix(model_prefix).split("/", 1)[0]
        if not path.startswith(model_prefix) or version not in self.versions:
            return httpx2.Response(404, json={"detail": "not found"})
        manifest_bytes, files = self.versions[version]
        prefix = f"{model_prefix}{version}/"
        if path == prefix + "manifest":
            return httpx2.Response(200, content=manifest_bytes)
        name = path.removeprefix(prefix + "files/")
        if not path.startswith(prefix + "files/") or name not in files:
            return httpx2.Response(404, json={"detail": "not found"})
        return self._file(request, name, files[name])

    def _assigned(self) -> httpx2.Response:
        if self.assigned_body is not None:
            return httpx2.Response(200, json=self.assigned_body)
        at = None if self.assigned is None else "2026-12-02T12:00:00Z"
        return httpx2.Response(
            200, json={"model": self.model, "version": self.assigned, "assigned_at": at}
        )

    def _file(self, request: httpx2.Request, name: str, data: bytes) -> httpx2.Response:
        if name in self.corrupt or name in self.corrupt_once:
            self.corrupt_once.discard(name)
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        start, status, headers = 0, 200, {}
        range_header = request.headers.get("range")
        if range_header and not self.ignore_range:
            start = int(range_header.removeprefix("bytes=").removesuffix("-"))
            status = 206
            headers["Content-Range"] = f"bytes {start}-{len(data) - 1}/{len(data)}"
        body = data[start:]
        if name in self.bad_encoding_once:
            self.bad_encoding_once.discard(name)
            return httpx2.Response(
                status, headers={**headers, "Content-Encoding": "gzip"}, content=b"not gzip"
            )
        if name in self.cut_once:
            body = body[: self.cut_once.pop(name)]
        if name in self.reset_once:
            return httpx2.Response(
                status, headers=headers, content=_reset_after(body, self.reset_once.pop(name))
            )
        return httpx2.Response(status, headers=headers, content=body)


def _reset_after(body: bytes, n: int) -> Iterator[bytes]:
    yield body[:n]
    raise httpx2.ReadError("connection reset by peer")
