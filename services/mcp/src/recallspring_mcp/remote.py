"""Remote connector (2026-11-27): the same tools over MCP streamable HTTP at ``/mcp``, for an assistant that runs on
another computer than RecallSpring (Codex and Antigravity connect from that computer; Claude from Anthropic's cloud).

Every request carries a connector token (``Authorization: Bearer rsc_...``, or ``X-API-Key: rsc_...``) or the access
token of an assistant that signed in (``Bearer rso_...``, OAuth, ADR-016 §9). Without one the answer is 401 with
``WWW-Authenticate: Bearer resource_metadata=...``, which starts the assistant's sign-in. The RecallSpring API checks
the token as it checks any connector request: stored there only as a hash, revocable in Settings, counted towards
the daily limit and recorded in History. This process keeps no secrets of its own: only, in memory, which tokens
the API accepted in the last few minutes (never past a signed-in token's end), which it refused in the last minute,
and which MCP session belongs to which connector token or sign-in, so one cannot use another's session.

After the review of 2026-12-07: tokens are checked with one shared client (a random token costs no client of its
own), and there is one API client per connector token or per sign-in, not per access token: a signed-in
assistant's hourly new token replaces the one its client holds, so its MCP session goes on, and nothing piles up.
Since 2026-12-08 the checker holds no token at all, every client sends its token with each request over one shared
HTTP client (one connection pool), and the 401 points at the sign-in only when the API says it offers it for this
very address (a connector whose public address the API does not know would send an assistant in a circle).
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .client import RecallSpringClient

TOKEN_PREFIX = "rsc_"
SIGNED_IN_PREFIX = "rso_"  # an assistant that signed in (OAuth)
MAX_TOKEN_CHARS = 200
MAX_CLIENTS = 5000  # connector tokens and sign-ins served at once; the least recently used is closed past this
REFUSED_SECONDS = 60.0  # a refused token is answered without asking the API for this long (ADR-016 §7)
REFUSED_MAX = 10_000
OFFER_SECONDS = 60.0  # how long the API's answer "sign-in is offered here" (or not) is kept
SESSION_HEADER = b"mcp-session-id"

request_client: contextvars.ContextVar[RecallSpringClient | None] = contextvars.ContextVar(
    "recallspring_request_client", default=None
)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


Header = tuple[bytes, bytes]


async def _json(send: Send, status: int, error: str, description: str, *headers: Header) -> None:
    data = json.dumps({"error": error, "error_description": description}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode()), *headers],
        }
    )
    await send({"type": "http.response.body", "body": data})


def challenge(resource_metadata: str | None, error: str | None = None) -> Header:
    """``WWW-Authenticate`` for a 401: where the assistant finds how to sign in (RFC 9728 §5.1)."""
    value = 'Bearer realm="RecallSpring"'
    if error:
        value += f', error="{error}"'
    if resource_metadata:
        value += f', resource_metadata="{resource_metadata}"'
    return (b"www-authenticate", value.encode("latin-1"))


NEEDED = "Sign in to RecallSpring, or use a RecallSpring connector token."
NOT_OURS = "This is not a RecallSpring connector token or sign-in."
REVOKED = (
    "This connector token or sign-in is invalid, expired or was revoked. Sign in again, or make a new token in "
    "RecallSpring: Settings, Assistants."
)
LIMIT = "RecallSpring's daily connector limit is reached. Change it in Settings or continue tomorrow."
DOWN = "RecallSpring is not reachable right now. Try again later."
NO_SESSION = "Unknown session; connect again."


def _bearer(value: str) -> str:
    value = value.strip()
    return value[7:].strip() if value[:7].lower() == "bearer " else ""


def token_from(headers: dict[bytes, bytes]) -> str:
    """The connector token from ``Authorization: Bearer rsc_...``, or else from ``X-API-Key: rsc_...`` (2026-11-29):
    Claude's custom connectors keep the Authorization header for OAuth and let a fixed credential go only under
    approved names such as x-api-key. Same token, same checks; "Bearer " in front of it there is accepted too."""
    token = _bearer(headers.get(b"authorization", b"").decode("latin-1"))
    if token:
        return token
    key = headers.get(b"x-api-key", b"").decode("latin-1").strip()
    return _bearer(key) or key


class TokenGate:
    """ASGI middleware in front of the MCP app: a connector token or sign-in on every request, checked with the API."""

    def __init__(
        self,
        app: ASGIApp,
        client_for: Callable[[str], RecallSpringClient],
        *,
        recheck_seconds: float = 300.0,
        max_sessions: int = 1000,
        max_clients: int = MAX_CLIENTS,
        clock: Callable[[], float] = time.monotonic,
        resource_metadata: str | None = None,
        resource: str | None = None,
    ) -> None:
        """``resource_metadata``: where an assistant reads how to sign in. With ``resource`` (``<public>/mcp``) it is
        named only while the API's own metadata names that resource (asked at most once a minute)."""
        self.app = app
        self.resource_metadata = resource_metadata
        self.resource = resource
        self.offered: tuple[float, bool] | None = None  # (until, the API's answer)
        self.client_for = client_for
        self.recheck_seconds = recheck_seconds
        self.max_sessions = max_sessions
        self.max_clients = max_clients
        self.clock = clock
        self.checker: RecallSpringClient | None = None  # checks every token (one per request), keeps none
        # identity (a connector token's digest, or "sign-in:<id>") -> its API client, least recently used first
        self.clients: OrderedDict[str, RecallSpringClient] = OrderedDict()
        self.held: dict[str, tuple[str, float]] = {}  # identity -> (digest of the token its client holds, its end)
        # token digest -> (identity, until when it counts as accepted without asking the API again): recheck_seconds,
        # or less when a signed-in assistant's access token ends sooner
        self.accepted: OrderedDict[str, tuple[str, float]] = OrderedDict()
        # token digest -> until when it is refused without asking the API (ADR-016 §7): a client that keeps
        # sending a wrong or revoked token costs nothing. A refused token never becomes valid (tokens are random).
        self.refused: OrderedDict[str, float] = OrderedDict()
        self.sessions: OrderedDict[str, str] = OrderedDict()  # MCP session id -> identity

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        token = token_from(headers)
        if not token:
            await _json(send, 401, "invalid_request", NEEDED, challenge(await self._metadata()))
            return
        if not token.startswith((TOKEN_PREFIX, SIGNED_IN_PREFIX)) or len(token) > MAX_TOKEN_CHARS:
            await _json(send, 401, "invalid_token", NOT_OURS, challenge(await self._metadata(), "invalid_token"))
            return
        digest = _digest(token)
        if self.refused.get(digest, float("-inf")) > self.clock():
            await self._refuse(send, 401)
            return
        entry = self.accepted.get(digest)
        if entry is None or self.clock() >= entry[1] or entry[0] not in self.clients:
            status, body = await self._checker().hello(token)
            if status != 200:
                await self._forget_token(digest)
                if status in (401, 403):
                    self._remember_refused(digest)
                await self._refuse(send, status)
                return
            identity = await self._accept(token, digest, body)
        else:
            identity = entry[0]
            self.accepted.move_to_end(digest)
        self.clients.move_to_end(identity)
        client = self.clients[identity]
        session = headers.get(SESSION_HEADER, b"").decode("latin-1")
        if session and self.sessions.get(session) != identity:
            await _json(send, 404, "session_not_found", NO_SESSION)
            return

        async def remember_session(message: Message) -> None:
            if message["type"] == "http.response.start" and not session:
                new = dict(message.get("headers", [])).get(SESSION_HEADER)
                if new:
                    self.sessions[new.decode("latin-1")] = identity
                    while len(self.sessions) > self.max_sessions:
                        self.sessions.popitem(last=False)
            await send(message)

        reset = request_client.set(client)  # a new session's server task keeps the client of the request that began it
        try:
            await self.app(scope, receive, remember_session)
        finally:
            request_client.reset(reset)

    def _checker(self) -> RecallSpringClient:
        if self.checker is None:
            self.checker = self.client_for("")  # no token of its own: each check sends the one it checks
        return self.checker

    async def _metadata(self) -> str | None:
        """The ``resource_metadata`` to name in a 401: only while the API offers sign-in for this resource."""
        if self.resource_metadata is None or self.resource is None:
            return self.resource_metadata
        now = self.clock()
        if self.offered is None or now >= self.offered[0]:
            answer = await self._checker().sign_in_offered(self.resource)
            # Not reachable: not named, and asked again soon.
            self.offered = (now + (OFFER_SECONDS if answer is not None else 5.0), bool(answer))
        return self.resource_metadata if self.offered[1] else None

    async def _accept(self, token: str, digest: str, body: dict[str, Any]) -> str:
        """Remember an accepted token; its identity's client holds the newest of its tokens."""
        sign_in = body.get("sign_in")
        identity = f"sign-in:{sign_in}" if isinstance(sign_in, str) and sign_in else digest
        seconds = body.get("expires_in")
        ends = self.clock() + (float(seconds) if isinstance(seconds, (int, float)) else math.inf)
        held = self.held.get(identity)
        client = self.clients.get(identity)
        if client is None:
            client = self.clients[identity] = self.client_for(token)
            self.held[identity] = (digest, ends)
        elif held is not None and held[0] != digest and ends >= held[1]:
            client.set_token(token)  # the sign-in's next hourly token: same client, same MCP session
            self.accepted.pop(held[0], None)
            self.held[identity] = (digest, ends)
        self.accepted.pop(digest, None)
        self.accepted[digest] = (identity, min(self.clock() + self.recheck_seconds, ends))
        while len(self.accepted) > 4 * self.max_clients:
            self.accepted.popitem(last=False)
        while len(self.clients) > self.max_clients:
            old, gone = self.clients.popitem(last=False)
            self.held.pop(old, None)
            await gone.aclose()
        return identity

    async def _forget_token(self, digest: str) -> None:
        """A token the API no longer accepts: if its identity's client holds it, that client is closed (a session
        still holding it fails its next call, as it should: the token is no longer valid)."""
        entry = self.accepted.pop(digest, None)
        identity = entry[0] if entry is not None else digest
        held = self.held.get(identity)
        if held is not None and held[0] == digest:
            self.held.pop(identity, None)
            if (gone := self.clients.pop(identity, None)) is not None:
                await gone.aclose()

    def _remember_refused(self, digest: str) -> None:
        self.refused.pop(digest, None)
        self.refused[digest] = self.clock() + REFUSED_SECONDS
        while len(self.refused) > REFUSED_MAX:
            self.refused.popitem(last=False)

    async def _refuse(self, send: Send, status: int) -> None:
        if status in (401, 403):
            await _json(send, 401, "invalid_token", REVOKED, challenge(await self._metadata(), "invalid_token"))
        elif status == 429:
            await _json(send, 429, "daily_limit", LIMIT)
        else:
            await _json(send, 503, "unavailable", DOWN)


def security_for(public_url: str, port: int) -> TransportSecuritySettings:
    """Only the public address and this computer may call (DNS rebinding protection stays on)."""
    parts = urlsplit(public_url)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[parts.netloc, f"127.0.0.1:{port}", f"localhost:{port}"],
        allowed_origins=[f"{parts.scheme}://{parts.netloc}"],
    )


def build_app(
    mcp: Any,
    client_for: Callable[[str], RecallSpringClient],
    security: TransportSecuritySettings,
    **gate: Any,
) -> TokenGate:
    """The MCP app at /mcp behind the token gate. JSON responses (no event stream): simpler behind a proxy.
    ``resource_metadata``: the address an assistant reads to sign in (``<public>/.well-known/...``)."""
    inner = mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, transport_security=security)
    return TokenGate(inner, client_for, **gate)
