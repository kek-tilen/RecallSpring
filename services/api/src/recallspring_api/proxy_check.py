"""Is the proxy in front of RecallSpring trusted? (OG3/OG6, 2026-12-10)

Behind a reverse proxy the limits (sign-in, OAuth, per address) see each learner's address only when the proxy is in
``RS_TRUSTED_PROXIES``; otherwise every request seems to come from the proxy, and one busy learner slows sign-ins for
everyone. A request that carries ``X-Forwarded-For`` from a private address that was not believed (the server's
proxy handling leaves such a request's address as it is) is the sign. Settings › Server warns the operator while one
was seen in the last hour. In memory only; nothing is stored.
"""

from __future__ import annotations

import ipaddress
import threading
import time
from typing import Any

WINDOW_SECONDS = 3600

_lock = threading.Lock()
_seen: tuple[str, float] | None = None


def note(scope: dict[str, Any]) -> None:
    global _seen
    forwarded = next((v for k, v in scope.get("headers") or [] if k == b"x-forwarded-for"), None)
    client = scope.get("client")
    if forwarded is None or not client:
        return
    host = str(client[0])
    if host in {a.strip() for a in forwarded.decode("latin-1").split(",")}:
        return  # the proxy was believed: the address is the learner's
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if address.is_private or address.is_loopback:
        with _lock:
            _seen = (host, time.monotonic())


def warning() -> dict[str, str] | None:
    """The untrusted proxy's address, while one was seen in the last hour."""
    with _lock:
        seen = _seen
    if seen is None or time.monotonic() - seen[1] > WINDOW_SECONDS:
        return None
    return {"address": seen[0]}


def forget() -> None:
    global _seen
    with _lock:
        _seen = None


class ProxyCheck:
    """ASGI middleware: notes requests from an untrusted proxy; changes nothing."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            note(scope)
        await self.app(scope, receive, send)
