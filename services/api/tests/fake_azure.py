"""A fake Azure Blob container for the off-site copy tests (offsite.py): an add-only key (Create + List), so like
Azure it refuses to overwrite a blob, checks every block's MD5 and lists committed blobs only, a page at a time."""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit
from xml.sax.saxutils import escape

import httpx

ACCOUNT = "rsbackuptest"
CONTAINER = "recallspring-offsite"
SIG = "c2VjcmV0LXNpZ25hdHVyZS1kby1ub3Qtc2hvdw%3D%3D"


def sas(expires: str = "2027-09-30T21:59:59Z", permissions: str = "cl", **extra: str) -> str:
    params = {"sp": permissions, "st": "2026-11-01T00:00:00Z", "se": expires, "spr": "https", "sv": "2026-04-06"}
    params |= {"sr": "c", **extra}
    query = "&".join(f"{k}={v}" for k, v in params.items()) + f"&sig={SIG}"
    return f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}?{query}"


def _md5(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()


@dataclass
class FakeAzure:
    blobs: dict[str, bytes] = field(default_factory=dict)
    blocks: dict[tuple[str, str], bytes] = field(default_factory=dict)
    log: list[tuple[str, str]] = field(default_factory=list)  # (method, blob name or "list")
    deny: bool = False
    fail_after: int | None = None  # let this many block uploads through, then answer 500 to the next one
    damage_next: int = 0  # flip a byte of this many blocks on the way
    page: int = 3

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        parts = urlsplit(str(request.url))
        assert parts.hostname == f"{ACCOUNT}.blob.core.windows.net", parts.hostname
        assert request.headers.get("x-ms-version") == "2026-04-06"
        query = dict(parse_qsl(parts.query))
        if self.deny or f"sig={SIG}" not in parts.query:
            return self._error(403, "AuthenticationFailed")
        path = unquote(parts.path).lstrip("/")
        container, _, name = path.partition("/")
        if container != CONTAINER:
            return self._error(404, "ContainerNotFound")
        if request.method == "GET" and query.get("comp") == "list":
            self.log.append(("GET", "list"))
            return self._list(query.get("prefix", ""), query.get("marker", ""))
        if request.method != "PUT" or not name:
            return self._error(400, "UnsupportedHttpVerb")
        body = request.content
        comp = query.get("comp")
        if comp == "block":
            self.log.append(("PUT block", name))
            if self.fail_after is not None:
                if self.fail_after == 0:
                    self.fail_after = None
                    return self._error(500, "InternalError")
                self.fail_after -= 1
            if self.damage_next:
                self.damage_next -= 1
                body = bytes([body[0] ^ 1]) + body[1:]
            if request.headers.get("Content-MD5") != _md5(body):
                return self._error(400, "Md5Mismatch")
            self.blocks[(name, query["blockid"])] = body
            return httpx.Response(201)
        if name in self.blobs:  # Create only: never an overwrite
            return self._error(409, "BlobAlreadyExists")
        if comp == "blocklist":
            self.log.append(("PUT blocklist", name))
            ids = re.findall(r"<Latest>([^<]+)</Latest>", body.decode())
            self.blobs[name] = b"".join(self.blocks.pop((name, i)) for i in ids)
            return httpx.Response(201)
        self.log.append(("PUT", name))
        assert request.headers.get("x-ms-blob-type") == "BlockBlob"
        if request.headers.get("Content-MD5") != _md5(body):
            return self._error(400, "Md5Mismatch")
        self.blobs[name] = body
        return httpx.Response(201)

    def _list(self, prefix: str, marker: str) -> httpx.Response:
        names = sorted(n for n in self.blobs if n.startswith(prefix) and n > marker)
        shown, more = names[: self.page], names[self.page :]
        items = "".join(
            f"<Blob><Name>{escape(n)}</Name><Properties><Content-Length>{len(self.blobs[n])}</Content-Length>"
            "</Properties></Blob>"
            for n in shown
        )
        nxt = escape(shown[-1]) if more else ""
        xml = f'<?xml version="1.0" encoding="utf-8"?><EnumerationResults><Blobs>{items}</Blobs>'
        xml += f"<NextMarker>{nxt}</NextMarker></EnumerationResults>"
        return httpx.Response(200, content=xml.encode(), headers={"Content-Type": "application/xml"})

    def _error(self, status: int, code: str) -> httpx.Response:
        return httpx.Response(
            status, headers={"x-ms-error-code": code}, content=f"<Error><Code>{code}</Code></Error>".encode()
        )

    def names(self, prefix: str = "") -> list[str]:
        return sorted(n for n in self.blobs if n.startswith(prefix))

    def download(self, prefix: str, into: Any) -> None:
        """Like azcopy of one weekly folder: the part after ``prefix`` becomes the path."""
        for name, data in self.blobs.items():
            if name.startswith(prefix):
                dest = into / name[len(prefix) :]
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
