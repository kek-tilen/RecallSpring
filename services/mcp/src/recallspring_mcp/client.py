"""HTTP client for the RecallSpring connector API (``/api/v1/connector``) with friendly, secret-free errors."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_API_URL = "http://127.0.0.1:4318"

# Calls to the API at once (2026-12-01; per token since ADR-016 §7, 2026-12-07): an assistant may run 20 tool calls
# in parallel (e.g. reading every section of a chapter); each connector token sends at most API_CONCURRENCY of them
# at a time, and the whole process at most API_TOTAL, so one learner's assistant never slows another's and a burst
# never takes every database connection. The rest wait their turn instead of arriving together.
API_CONCURRENCY = max(1, min(int(os.environ.get("RS_MCP_API_CONCURRENCY", "4") or 4), 32))
API_TOTAL = max(1, min(int(os.environ.get("RS_MCP_API_TOTAL", "16") or 16), 256))
_total: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}


def _per_loop(slots: dict[asyncio.AbstractEventLoop, asyncio.Semaphore], size: int) -> asyncio.Semaphore:
    """One semaphore per event loop (tests and the stdio server each run their own)."""
    loop = asyncio.get_running_loop()
    slot = slots.get(loop)
    if slot is None:
        for old in [lp for lp in slots if lp.is_closed()]:
            del slots[old]
        slot = slots[loop] = asyncio.Semaphore(size)
    return slot


@asynccontextmanager
async def _api_slot(own: dict[asyncio.AbstractEventLoop, asyncio.Semaphore]) -> AsyncIterator[None]:
    """The token's own slot first, then one of the process's."""
    async with _per_loop(own, API_CONCURRENCY), _per_loop(_total, API_TOTAL):
        yield


def default_token_file() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "RecallSpring" if base else Path.home() / ".config" / "recallspring"
    return root / "connector-token"


class ConnectorError(ToolError):
    """An anticipated failure; the message is shown to Claude and never contains tokens or learner text."""


def http_client(api_url: str, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The HTTP client for the connector API, without a token: each request sends its own. The remote connector
    shares one between every connector token and sign-in (one connection pool and TLS context, 2026-12-08)."""
    return httpx.AsyncClient(
        base_url=f"{api_url.rstrip('/')}/api/v1/connector",
        headers={"User-Agent": "recallspring-mcp"},
        timeout=httpx.Timeout(30.0, connect=5.0),
        transport=transport,
    )


class RecallSpringClient:
    """One connector token's (or sign-in's) calls. ``shared``: an HTTP client from ``http_client`` that this one
    uses but does not close; otherwise it has its own."""

    def __init__(
        self,
        api_url: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        shared: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self._slots: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}  # this token's own (_api_slot)
        self._token = token
        self._owns_http = shared is None
        self._http = shared if shared is not None else http_client(self.api_url, transport)

    def _auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    @classmethod
    def from_environment(cls) -> RecallSpringClient:
        api_url = os.environ.get("RS_API_URL", DEFAULT_API_URL)
        path = Path(os.environ.get("RS_CONNECTOR_TOKEN_FILE") or default_token_file())
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ConnectorError(
                f"No connector token found at {path}. Create one with "
                "`recallspring connector-token --username <you>` (see docs/connector-setup.md)."
            ) from exc
        if not token:
            raise ConnectorError(f"The connector token file {path} is empty.")
        return cls(api_url, token)

    async def get(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        return await self._send("GET", path, params=clean)

    async def get_bytes(self, path: str) -> tuple[bytes, str]:
        """Raw response body and its content type (images)."""
        try:
            async with _api_slot(self._slots):
                response = await self._http.request("GET", path, headers=self._auth())
        except httpx.TransportError as exc:
            raise ConnectorError(
                f"RecallSpring is not reachable at {self.api_url}. Start the RecallSpring API and try again."
            ) from exc
        if response.status_code >= 400:
            raise ConnectorError(_error_message(response))
        return response.content, response.headers.get("content-type", "application/octet-stream")

    async def post(self, path: str, payload: Any, idempotency_key: str | None = None) -> Any:
        headers = {"Idempotency-Key": idempotency_key or str(uuid.uuid4())}
        return await self._send("POST", path, json=payload, headers=headers)

    async def post_file(
        self, path: str, fields: dict[str, str], file: tuple[str, bytes], idempotency_key: str | None = None
    ) -> Any:
        headers = {"Idempotency-Key": idempotency_key or str(uuid.uuid4())}
        return await self._send("POST", path, data=fields, files={"file": file}, headers=headers)

    async def _send(self, method: str, path: str, **kwargs: Any) -> Any:
        kwargs["headers"] = {**kwargs.get("headers", {}), **self._auth()}
        try:
            async with _api_slot(self._slots):
                response = await self._http.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise ConnectorError(
                f"RecallSpring is not reachable at {self.api_url}. Start the RecallSpring API and try again."
            ) from exc
        if response.status_code >= 400:
            raise ConnectorError(_error_message(response))
        return response.json()

    async def hello(self, token: str | None = None) -> tuple[int, dict[str, Any]]:
        """``GET /hello`` (the remote connector's token check) for ``token`` (default: this client's own): the
        status (200 accepted, 401 invalid or revoked, 429 daily limit, 0 when the API is not reachable) and, on 200,
        the body: ``client``, and for an assistant that signed in (OAuth) ``expires_in`` (seconds until its access
        token ends) and ``sign_in`` (its sign-in's id). Nothing is kept on the client, so one client can check
        many tokens at once."""
        headers = {"Authorization": f"Bearer {token}"} if token is not None else self._auth()
        try:
            async with _api_slot(self._slots):
                response = await self._http.get("/hello", headers=headers)
        except httpx.TransportError:
            return 0, {}
        if response.status_code != 200:
            return response.status_code, {}
        try:
            body = response.json()
        except ValueError:
            body = {}
        return 200, body if isinstance(body, dict) else {}

    def set_token(self, token: str) -> None:
        """A signed-in assistant's next access token (hourly): the same sign-in keeps its client and MCP session."""
        self._token = token

    async def sign_in_offered(self, resource: str) -> bool | None:
        """Whether the API offers assistants' sign-in for ``resource`` (``<public>/mcp``): its protected-resource
        metadata names exactly that. None when the API cannot be reached."""
        try:
            response = await self._http.get(f"{self.api_url}/.well-known/oauth-protected-resource/mcp")
        except httpx.TransportError:
            return None
        if response.status_code != 200:
            return False
        try:
            body = response.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("resource") == resource

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()


def _problem(item: dict[str, Any]) -> str:
    where = ".".join(str(part) for part in item.get("loc", []) if part != "body") or "request"
    return f"{where} ({item.get('type', 'invalid')})"


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):  # not RecallSpring's own answer: a proxy in front of it, or a restart (2026-12-17)
        if response.status_code >= 500:
            return (
                f"[{response.status_code} unavailable] RecallSpring did not answer just now; the server may be "
                f"restarting. Try again in a minute. Before repeating a change, check whether it was saved."
            )
        body = {}
    code = body.get("code", "error")
    message = body.get("message", "RecallSpring could not complete the request.")
    details = body.get("details") or {}
    if code == "too_many_requests":  # the learner's per-minute limit (ADR-016 §7): wait, then go on
        wait = details.get("retry_after") if isinstance(details, dict) else None
        wait = wait if isinstance(wait, int) and 0 < wait <= 3600 else 10
        return (
            f"[429 too_many_requests] RecallSpring is getting too many requests from this account right now. "
            f"Nothing was lost. Wait about {wait} seconds, then try again, one call at a time."
        )
    reason = details.get("reason") if isinstance(details, dict) else None
    suffix = f" ({reason})" if reason else ""
    problems = details.get("problems") if isinstance(details, dict) else None
    if isinstance(problems, list) and problems:  # which fields were wrong (never the values sent): fix and call again
        named = [_problem(item) for item in problems[:5] if isinstance(item, dict)]
        if named:
            message = f"{message.rstrip('.')}: {', '.join(named)}."
    return f"[{response.status_code} {code}] {message}{suffix}"
