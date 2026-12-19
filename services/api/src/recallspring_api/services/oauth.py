"""Assistants sign in to RecallSpring (OAuth 2.1 for the remote connector, ADR-016 §9, 2026-12-07).

An assistant that reaches ``/mcp`` from elsewhere (Claude from Anthropic's cloud, Codex on another computer) gets a
401 that points at this server's metadata, opens RecallSpring's own sign-in page, and the learner presses Allow. It
then holds an access token (one hour) and a refresh token (30 days, each used once), checked by the API like a
connector token: the same daily limit, per-learner limits and grade labels, and Disconnect works at once.

Follows the MCP authorization specification (2025-11-25; 2026-07-28 where it differs): authorization code with PKCE
S256 only, the ``resource`` parameter bound to ``<remote_url>/mcp``, ``iss`` in every answer to the app, client ID
metadata documents (the app's ``client_id`` is an https address this server reads) and dynamic registration for
apps without one. Public clients only: no app has a secret.

Which apps may sign in (2026-12-07): on Cloud only the known return addresses (claude.ai, claude.com, chatgpt.com)
and apps on the learner's own computer (loopback); a server of one's own accepts any https app, and its page warns
that RecallSpring does not know it. Every new sign-in shows the page; refreshing a running one never asks.

Codes, refresh and access tokens and request ids are random and stored only as SHA-256 hashes. A code works once
within a minute; using it again ends the sign-in it made. A refresh token used twice ends its sign-in too, unless the
second use comes within a few seconds of the first from the same address (an app that retried; History shows it).

After the independent review of 2026-12-07: "known" means an exact documented return address (Claude's and
ChatGPT's callbacks) or Claude Code's published metadata address, never an app's own name; every app on the
learner's computer gets the "only if you started it" warning; errors go back automatically only to known and
loopback addresses; reading a metadata document has a deadline for the whole read and holds no database connection;
sign-in is offered only on an https address (or this computer's).
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from .. import clock
from ..ai import openai_compat
from ..config import get_settings
from ..models import OAuthBlockedHost, OAuthClient, OAuthGrant, OAuthRequest, OAuthToken, User
from ..security import sha256_hex
from . import assistants
from .events import audit

SCOPE = "connector"
ACCESS_PREFIX = "rso_"  # what the remote connector forwards; connector tokens are rsc_
REFRESH_PREFIX = "rsr_"
CODE_PREFIX = "rsa_"
CLIENT_PREFIX = "rsoc_"
ACCESS_SECONDS = 3600
REFRESH_DAYS = 30
REQUEST_MINUTES = 10
CODE_SECONDS = 60
METADATA_HOURS = 24  # a client's metadata document is read again after this long
UNSTARTED_HOURS = 24  # an app that never started a sign-in is removed after this long
KEEP_CLIENT_DAYS = 365  # an app that started one is kept this long after its last use (it holds its client_id)
REFRESH_GRACE_SECONDS = 30  # a refresh token used again this soon: refused, but the sign-in is not ended
MAX_METADATA_BYTES = 16_384
METADATA_SECONDS = 5.0  # the whole read of a metadata document: connecting, headers and body (a watchdog)
METADATA_READ_SECONDS = 2.0  # each step of it (the watchdog's cut takes effect within this much)
METADATA_AT_ONCE = 8  # metadata documents read at the same time, server-wide
METADATA_PER_CALLER = 2  # of which one caller (address or IPv6 /64) may hold this many
METADATA_PER_PROVIDER = 6  # Claude's or ChatGPT's servers, which read for every learner (OG3, api/oauth.py caller)
METADATA_STALE_DAYS = 7  # a stored document this old still serves when reading it again fails or is busy
FAILED_SECONDS = 60.0  # a metadata address that could not be read is not read again for this long
FAILED_MAX = 1000
MAX_OPEN_REQUESTS = 5000  # unanswered sign-in requests, server-wide: past this the oldest expire (last resort)
REFRESHED_MAX = 10_000  # refresh tokens whose first use's caller is remembered (for the grace period)
MAX_REDIRECT_URIS = 10
MAX_URI_CHARS = 2048

# Return addresses RecallSpring knows (2026-12-07): the callbacks Claude's and ChatGPT's connector documentation name.
# Only these count as Claude or ChatGPT, and only these are accepted from the internet on Cloud.
KNOWN_CALLBACKS: dict[str, str] = {
    "https://claude.ai/api/mcp/auth_callback": "claude",
    "https://claude.com/api/mcp/auth_callback": "claude",
    "https://chatgpt.com/connector_platform_oauth_redirect": "chatgpt",
}
_CHATGPT_CALLBACK = re.compile(r"https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]{1,100}")  # per-connector form
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
CLAUDE_CODE_CLIENT = "https://claude.ai/oauth/claude-code-client-metadata"
# OpenAI's published metadata address for Codex, which the ChatGPT app on a computer also signs in with (it includes
# Codex since 2026; seen 2026-12-10). On the learner's computer only (loopback), so it is never "verified": any app
# there could name it. It only lets RecallSpring count such a sign-in for ChatGPT as well as for Codex.
OPENAI_CODEX_CLIENT = "https://chatgpt.com/oauth/codex/client.json"
# An app on the learner's computer names itself; the name only picks the label for its grades, never "known".
_NAME_HINTS = (("codex", "codex"), ("claude", "claude"), ("antigravity", "antigravity"), ("gemini", "antigravity"))
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")  # base64url of a SHA-256, no padding
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# Tests replace this (httpx.MockTransport); None is the real network.
TRANSPORT: httpx.BaseTransport | None = None

_fetching = threading.BoundedSemaphore(METADATA_AT_ONCE)
_reading: dict[str, int] = {}  # caller -> metadata reads it holds now
_failed: dict[str, tuple[float, str]] = {}  # metadata address -> (until, reason)
_refreshed: dict[str, tuple[float, str]] = {}  # refresh token hash -> (first used, by which caller)
_memory_lock = threading.Lock()


def reset_memory() -> None:
    """Tests: forget metadata addresses that could not be read, reads in progress and refresh callers."""
    with _memory_lock:
        _failed.clear()
        _reading.clear()
        _refreshed.clear()


def bad_text(value: str) -> bool:
    """Control characters, or text that cannot be stored (a lone surrogate such as ``"\\ud800"`` from JSON)."""
    if _CONTROL.search(value):
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


class OAuthError(Exception):
    """An answer to the app in OAuth's own form: ``{"error": …, "error_description": …}``."""

    def __init__(self, status: int, error: str, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.error = error
        self.description = description


class PageError(Exception):
    """A request the learner cannot be sent back from (unknown app, wrong return address): RecallSpring's own page."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------- the server's addresses


def issuer() -> str | None:
    """This server's address (``RS_REMOTE_URL``) when sign-in is offered: the remote connector has an address, and
    it is https or this computer's (codes and tokens never travel unencrypted over a network; connector tokens keep
    working on an http address as before)."""
    url = get_settings().remote_url
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname or ""
    on_this_computer = host in LOOPBACK or host.endswith(".localhost")
    if parts.scheme != "https" and not (parts.scheme == "http" and on_this_computer):
        return None
    return url.rstrip("/")


def enabled() -> bool:
    return issuer() is not None


def resource() -> str:
    base = issuer()
    assert base is not None
    return f"{base}/mcp"


def resource_metadata_url() -> str:
    return f"{issuer()}/.well-known/oauth-protected-resource/mcp"


def protected_resource_metadata() -> dict[str, Any]:
    return {
        "resource": resource(),
        "authorization_servers": [issuer()],
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "RecallSpring",
    }


def authorization_server_metadata() -> dict[str, Any]:
    base = issuer()
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [SCOPE],
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


# ---------------------------------------------------------------- return addresses


def _cloud() -> bool:
    return get_settings().deployment == "cloud"


def _loopback(parts: Any) -> bool:
    return parts.scheme == "http" and (parts.hostname or "") in LOOPBACK


def known_callback(uri: str) -> str | None:
    """The assistant behind one of the documented return addresses (exactly), or None."""
    return KNOWN_CALLBACKS.get(uri) or ("chatgpt" if _CHATGPT_CALLBACK.fullmatch(uri) else None)


def redirect_refusal(uri: Any) -> str | None:
    """Why a return address may not be registered, or None. https with a plain host name and the default port (on
    Cloud only the known callbacks), or an app on the learner's own computer (http on loopback, any port). No
    fragment, no user name, no control characters or backslashes, no other scheme."""
    if not isinstance(uri, str) or not uri or len(uri) > MAX_URI_CHARS:
        return "a return address must be text of at most 2048 characters"
    if bad_text(uri) or "\\" in uri or " " in uri:
        return "a return address must not contain spaces, backslashes or control characters"
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 - raises on a port that is not a number
    except ValueError:
        return "a return address is not a valid address"
    if parts.fragment or "#" in uri or parts.username or parts.password or not parts.hostname:
        return "a return address must have a host and no fragment or user name"
    if _loopback(parts):
        return None
    if parts.scheme != "https":
        return "a return address must use https, or http on this computer (127.0.0.1, localhost)"
    if parts.port is not None or not _HOST.fullmatch(parts.hostname) or parts.netloc != parts.hostname:
        return "a return address must use a plain host name and the default port"
    if _cloud() and known_callback(uri) is None:
        return "this server accepts sign-ins only from known assistants and apps on your own computer"
    return None


# OG6 (2026-12-10): return addresses the operator cannot block (block their single registrations instead).
PROTECTED_HOSTS = ("claude.ai", "claude.com", "chatgpt.com")


def return_host(uri: str) -> str:
    """The host of a return address in small letters; "" for an app on the learner's computer."""
    try:
        parts = urlsplit(uri)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    return "" if host in LOOPBACK else host


def blocked_host(db: Session, uri: str) -> str | None:
    """The blocked host (OG6) that covers this return address (the host itself or a parent domain), or None."""
    host = return_host(uri)
    if not host:
        return None
    for blocked in db.scalars(select(OAuthBlockedHost.host)):
        if host == blocked or host.endswith("." + blocked):
            return blocked
    return None


def client_blocked(db: Session, client: OAuthClient) -> bool:
    """Blocked by the operator: the app itself, or any of its return addresses."""
    return client.blocked_at is not None or any(blocked_host(db, str(u)) for u in client.redirect_uris)


def _trusted_return(uri: str) -> bool:
    """Errors may go back to the app on their own only at a known callback or on the learner's computer; any other
    app gets RecallSpring's page, so a link on this server cannot send a browser to an address anyone registered."""
    return known_callback(uri) is not None or _loopback(urlsplit(uri))


def _same_redirect(registered: str, given: str) -> bool:
    """Exact, except that an app on the learner's computer may listen on another port each time (RFC 8252 §7.3)."""
    if registered == given:
        return True
    a, b = urlsplit(registered), urlsplit(given)
    return (
        _loopback(a)
        and _loopback(b)
        and a.hostname == b.hostname
        and a.path == b.path
        and a.query == b.query
        and not b.fragment
    )


# ---------------------------------------------------------------- who is asking


@dataclass(frozen=True)
class Asking:
    assistant: str  # claude | codex | antigravity | chatgpt | other: the label of its grades and in Settings
    name: str  # shown on the page and in Settings
    known: bool  # verified: a documented callback, or Claude Code's published metadata address; never a name
    on_this_computer: bool
    return_host: str  # "claude.ai"; "" for this computer


def asking(client: OAuthClient, redirect_uri: str) -> Asking:
    parts = urlsplit(redirect_uri)
    host = parts.hostname or ""
    if (kind := known_callback(redirect_uri)) is not None:
        return Asking(kind, assistants.name_of(kind), True, False, host)
    if _loopback(parts):
        if client.client_id == CLAUDE_CODE_CLIENT:
            return Asking("claude", assistants.name_of("claude"), True, True, "")
        # Anyone can register an app with any name, so a name never makes it known: the page says "calling
        # itself" and warns. The name still picks the label for its grades (Codex has no verifiable identity).
        lowered = client.client_name.lower()
        kind = next((k for hint, k in _NAME_HINTS if hint in lowered), "other")
        return Asking(kind, client.client_name, False, True, "")
    return Asking("other", client.client_name, False, False, host)


# ---------------------------------------------------------------- clients


def _one_line(value: str) -> str:
    storable = value.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate becomes "?"
    return " ".join(_CONTROL.sub(" ", storable).split())


def _clean_name(value: Any, fallback: str) -> str:
    """An app's name as shown: one line, no control characters, storable, at most 100 characters."""
    text = _one_line(value) if isinstance(value, str) else ""
    return (text or _one_line(fallback) or "An app")[:100]


def _text_list(value: Any, default: list[str]) -> list[str] | None:
    if value is None:
        return default
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return value


def _check_redirects(uris: Any) -> list[str]:
    if not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS:
        raise OAuthError(400, "invalid_redirect_uri", f"redirect_uris must list 1 to {MAX_REDIRECT_URIS} addresses.")
    for uri in uris:
        if why := redirect_refusal(uri):
            raise OAuthError(400, "invalid_redirect_uri", f"{why}.")
    return [str(u) for u in uris]


def register(db: Session, body: Any) -> dict[str, Any]:
    """Dynamic registration (RFC 7591) for apps without a metadata document: a public client, never a secret."""
    if not isinstance(body, dict):
        raise OAuthError(400, "invalid_client_metadata", "The registration must be a JSON object.")
    uris = _check_redirects(body.get("redirect_uris"))
    if any(blocked_host(db, u) for u in uris):
        raise OAuthError(400, "invalid_redirect_uri", "This return address is blocked on this server.")
    method = body.get("token_endpoint_auth_method", "none")
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        raise OAuthError(400, "invalid_client_metadata", "Only public clients (no secret) can register here.")
    grants = _text_list(body.get("grant_types"), ["authorization_code", "refresh_token"])
    if grants is None or not set(grants) <= {"authorization_code", "refresh_token"}:
        raise OAuthError(400, "invalid_client_metadata", "Only authorization_code and refresh_token are offered.")
    types = _text_list(body.get("response_types"), ["code"])
    if types is None or set(types) - {"code"}:
        raise OAuthError(400, "invalid_client_metadata", "Only the response type code is offered.")
    row = OAuthClient(
        client_id=CLIENT_PREFIX + secrets.token_urlsafe(24),
        kind="registered",
        client_name=_clean_name(body.get("client_name"), "An app"),
        redirect_uris=uris,
        created_at=clock.now(),  # the same clock as tidy(), not the database's
    )
    db.add(row)
    db.flush()
    return {
        "client_id": row.client_id,
        "client_id_issued_at": int(clock.now().timestamp()),
        "client_name": row.client_name,
        "redirect_uris": uris,
        # A secret asked for is not given: this server has public clients only (RFC 7591 §3.2.1 lets it decide).
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }


def _metadata_address_refusal(url: str) -> str | None:
    if len(url) > 512:
        return "too long"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "not an address"
    if parts.scheme != "https" or not parts.hostname or parts.path in ("", "/") or parts.fragment:
        return "not an https address with a path"
    if parts.username or parts.password or parts.port not in (None, 443):
        return "not a plain https address"
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
        return "an IP address"
    except ValueError:
        pass
    # Never a fetch into this server's own network (the same guard as grading addresses; names are resolved).
    if not openai_compat.public_host(host):
        return "not on the internet"
    return None


def _read_metadata(url: str) -> bytes:
    """At most 16 KB, uncompressed, within METADATA_SECONDS for the whole read. A watchdog closes the client when
    the time is up, whichever step it is in (connecting, the status line and headers, the body), so a server that
    sends a byte now and then is cut off within METADATA_READ_SECONDS of the deadline (each step's own limit)."""
    expired = threading.Event()
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    client = httpx.Client(transport=TRANSPORT, timeout=METADATA_READ_SECONDS, follow_redirects=False)

    def cut_off() -> None:
        expired.set()
        client.close()

    watchdog = threading.Timer(METADATA_SECONDS, cut_off)
    watchdog.daemon = True
    watchdog.start()
    try:
        with client, client.stream("GET", url, headers=headers) as response:
            if response.status_code != 200:
                raise PageError("metadata_unavailable")
            if response.headers.get("content-encoding", "identity").strip().lower() not in ("", "identity"):
                raise PageError("metadata_unavailable")  # asked for identity: never inflate a body here
            content = bytearray()
            for chunk in response.iter_bytes():  # identity only (checked above): the bytes as sent
                content += chunk
                if len(content) > MAX_METADATA_BYTES:
                    raise PageError("metadata_too_large")
                if expired.is_set():
                    raise PageError("metadata_unavailable")
    except PageError:
        raise
    except Exception as exc:  # the watchdog closed the client under a read: whatever the library raised
        if expired.is_set():
            raise PageError("metadata_unavailable") from exc
        raise
    finally:
        watchdog.cancel()
    if expired.is_set():
        raise PageError("metadata_unavailable")
    return bytes(content)


def _take_place(caller: str) -> None:
    """One of METADATA_AT_ONCE reads, and at most METADATA_PER_CALLER of them for one caller (a provider:
    METADATA_PER_PROVIDER); never waits."""
    with _memory_lock:
        share = METADATA_PER_PROVIDER if caller.startswith("provider:") else METADATA_PER_CALLER
        if _reading.get(caller, 0) >= share or not _fetching.acquire(blocking=False):
            raise PageError("busy")
        _reading[caller] = _reading.get(caller, 0) + 1


def _give_place(caller: str) -> None:
    with _memory_lock:
        left = _reading.get(caller, 0) - 1
        if left > 0:
            _reading[caller] = left
        else:
            _reading.pop(caller, None)
        _fetching.release()


def _fetch_metadata(url: str, caller: str = "") -> dict[str, Any]:
    """The app's client ID metadata document: small JSON, https, no redirects, a few seconds at most. A few at once
    server-wide and two per caller; an address that could not be read is answered from memory for a minute."""
    if why := _metadata_address_refusal(url):
        raise PageError(f"metadata_address:{why}")
    now = time.monotonic()
    with _memory_lock:
        until, reason = _failed.get(url, (0.0, ""))
    if until > now:
        raise PageError(reason)
    _take_place(caller)
    try:
        doc = json.loads(_read_metadata(url))
        if not isinstance(doc, dict) or doc.get("client_id") != url:
            raise PageError("metadata_mismatch")
        if doc.get("token_endpoint_auth_method", "none") != "none":
            raise PageError("metadata_confidential")
        try:
            doc["redirect_uris"] = _check_redirects(doc.get("redirect_uris"))
        except OAuthError as exc:
            raise PageError("metadata_redirects") from exc
        return doc
    except PageError as exc:
        _remember_failure(url, exc.reason)
        raise
    except (httpx.HTTPError, ValueError, RecursionError) as exc:
        _remember_failure(url, "metadata_unavailable")
        raise PageError("metadata_unavailable") from exc
    finally:
        _give_place(caller)


def _remember_failure(url: str, reason: str) -> None:
    with _memory_lock:
        _failed.pop(url, None)
        _failed[url] = (time.monotonic() + FAILED_SECONDS, reason)
        while len(_failed) > FAILED_MAX:
            _failed.pop(next(iter(_failed)))


def find_client(db: Session, client_id: str, caller: str = "") -> OAuthClient | None:
    """A registered app, or a metadata app (read now when new or older than a day). None: unknown.

    The document is read with no database connection held (the session is rolled back first; nothing was written),
    so slow app servers cannot use up the pool; two first requests for one new app both end with the same row.
    When reading it again fails or every place is taken, a document stored in the last week still serves: an app
    that signed in here before is not shut out by its server's hiccup or by someone keeping the reads busy."""
    if not client_id or len(client_id) > 512 or bad_text(client_id):
        return None
    row = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
    if not client_id.startswith("https://"):
        return row if row is not None and row.kind == "registered" else None
    now = clock.now()
    if row is not None and row.fetched_at and now - row.fetched_at < timedelta(hours=METADATA_HOURS):
        return row
    stored_at = row.fetched_at if row is not None else None
    db.rollback()  # gives the connection back while the app's server answers
    try:
        doc = _fetch_metadata(client_id, caller)
    except PageError as exc:
        recent = stored_at is not None and now - stored_at < timedelta(days=METADATA_STALE_DAYS)
        if exc.reason in ("busy", "metadata_unavailable") and recent:
            return db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
        raise
    values = {
        "client_name": _clean_name(doc.get("client_name"), urlsplit(client_id).hostname or "An app"),
        "redirect_uris": doc["redirect_uris"],
        "fetched_at": now,
    }
    db.execute(
        pg_insert(OAuthClient)
        .values(id=uuid.uuid4(), client_id=client_id, kind="metadata", **values)
        .on_conflict_do_update(index_elements=[OAuthClient.client_id], set_=values)
    )
    fresh = select(OAuthClient).where(OAuthClient.client_id == client_id).execution_options(populate_existing=True)
    return db.scalar(fresh)


# ---------------------------------------------------------------- the sign-in request


def _error_redirect(uri: str, error: str, description: str, state: str | None) -> str:
    params = {"error": error, "error_description": description}
    if state is not None:
        params["state"] = state
    params["iss"] = issuer() or ""
    return uri + ("&" if "?" in uri else "?") + urlencode(params)


@dataclass(frozen=True)
class Started:
    """Either a request to show (``request_id`` for the page) or an answer for the app (``redirect``)."""

    request_id: str | None = None
    redirect: str | None = None


def start(db: Session, params: dict[str, str], *, repeated: frozenset[str] = frozenset(), caller: str = "") -> Started:
    """``GET /oauth/authorize``. Problems with the app or its return address show RecallSpring's own page
    (``PageError``): the learner is never sent to an address that was not checked. Other problems go back to the
    app as OAuth errors, but only to a known callback or the learner's computer; any other app gets the page too.
    Each caller has its own share of open requests (api/oauth.py); the server-wide number is a last resort."""
    if not enabled():
        raise PageError("not_offered")
    if repeated & {"client_id", "redirect_uri"}:  # which app, or where to: never a guess (OAuth 2.1 §3.1)
        raise PageError("invalid_request")
    client = find_client(db, params.get("client_id", ""), caller)
    if client is None:
        raise PageError("unknown_app")
    given = params.get("redirect_uri")
    if given is None:
        if len(client.redirect_uris) != 1:
            raise PageError("redirect_uri")
        redirect_uri = str(client.redirect_uris[0])
    else:
        redirect_uri = next((given for r in client.redirect_uris if _same_redirect(str(r), given)), "")
        if not redirect_uri or redirect_refusal(redirect_uri):
            raise PageError("redirect_uri")
    if client.blocked_at is not None or blocked_host(db, redirect_uri):
        raise PageError("blocked")
    state = params.get("state")
    if state is not None and (len(state) > 1024 or bad_text(state)):
        state = None  # not sent back; the request is refused below

    def back(error: str, description: str) -> Started:
        if not _trusted_return(redirect_uri):  # never an automatic redirect to an address anyone registered
            raise PageError(error)
        return Started(redirect=_error_redirect(redirect_uri, error, description, state))

    if repeated:
        return back("invalid_request", "A parameter was sent more than once.")
    if params.get("response_type") != "code":
        return back("unsupported_response_type", "Only response_type=code is offered.")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not _CHALLENGE.fullmatch(challenge):
        return back("invalid_request", "PKCE with code_challenge_method=S256 is required.")
    if params.get("state") is not None and state is None:
        return back("invalid_request", "state is too long or contains control characters.")
    scopes = set((params.get("scope") or SCOPE).split()) - {"offline_access"}
    if scopes - {SCOPE}:
        return back("invalid_scope", f"The only scope is {SCOPE}.")
    target = params.get("resource")
    if target is not None and target.rstrip("/") != resource():
        return back("invalid_target", f"The resource is {resource()}.")
    now = clock.now()
    unanswered = (OAuthRequest.decision.is_(None), OAuthRequest.expires_at > now)
    open_now = db.scalar(select(func.count()).select_from(OAuthRequest).where(*unanswered)) or 0
    if open_now >= MAX_OPEN_REQUESTS:
        # The last resort (2026-12-08): the oldest unanswered requests expire, so the newest (most likely a learner
        # who is at the page right now) always gets through; nobody can hold the whole server's share.
        oldest = select(OAuthRequest.id).where(*unanswered).order_by(OAuthRequest.expires_at)
        db.execute(
            update(OAuthRequest)
            .where(OAuthRequest.id.in_(oldest.limit(open_now - MAX_OPEN_REQUESTS + 1).scalar_subquery()))
            .values(expires_at=now)
        )
    raw = secrets.token_urlsafe(32)
    db.add(
        OAuthRequest(
            request_hash=sha256_hex(raw),
            client_row_id=client.id,
            redirect_uri=redirect_uri,
            code_challenge=challenge,
            state=state,
            scope=SCOPE,
            resource=resource(),
            expires_at=clock.now() + timedelta(minutes=REQUEST_MINUTES),
        )
    )
    client.last_used_at = clock.now()
    db.flush()
    return Started(request_id=raw)


def _open_request(db: Session, raw: str, *, lock: bool = False) -> tuple[OAuthRequest, OAuthClient]:
    from ..errors import ApiError

    query = select(OAuthRequest).where(OAuthRequest.request_hash == sha256_hex(raw or ""))
    row = db.scalar(query.with_for_update() if lock else query)
    gone = ApiError(
        410,
        "sign_in_request_gone",
        "This sign-in request was already answered or expired. Start again from your assistant.",
    )
    if row is None or row.decision is not None or row.expires_at <= clock.now() or not enabled():
        raise gone
    client = db.get(OAuthClient, row.client_row_id)
    if client is None:
        raise gone
    if client.blocked_at is not None or blocked_host(db, row.redirect_uri):  # blocked while the page was open (OG6)
        raise ApiError(403, "app_blocked", "The operator of this server has blocked this app.")
    return row, client


def request_view(db: Session, raw: str, user: User) -> dict[str, Any]:
    row, client = _open_request(db, raw)
    who = asking(client, row.redirect_uri)
    return {
        "assistant": who.assistant,
        "name": who.name,
        "client_name": client.client_name,
        "known": who.known,
        "on_this_computer": who.on_this_computer,
        "return_host": who.return_host,
        "username": user.username,
        "expires_at": row.expires_at.isoformat(),
    }


def decide(db: Session, raw: str, user: User, allow: bool, request_id: str | None) -> str:
    """The learner's answer; returns where the browser goes next (the app's return address)."""
    row, client = _open_request(db, raw, lock=True)
    now = clock.now()
    row.user_id = user.id
    row.decided_at = now
    row.decision = "allowed" if allow else "denied"
    if not allow:
        return _error_redirect(row.redirect_uri, "access_denied", "The learner did not allow it.", row.state)
    code = CODE_PREFIX + secrets.token_urlsafe(32)
    row.code_hash = sha256_hex(code)
    row.code_expires_at = now + timedelta(seconds=CODE_SECONDS)
    params = {"code": code}
    if row.state is not None:
        params["state"] = row.state
    params["iss"] = issuer() or ""
    db.flush()
    return row.redirect_uri + ("&" if "?" in row.redirect_uri else "?") + urlencode(params)


# ---------------------------------------------------------------- tokens


def _pkce_ok(verifier: str, challenge: str) -> bool:
    if not _VERIFIER.fullmatch(verifier):
        return False
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return secrets.compare_digest(digest, challenge)


def _issue(db: Session, grant: OAuthGrant) -> dict[str, Any]:
    now = clock.now()
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
    db.add(
        OAuthToken(
            grant_id=grant.id,
            kind="access",
            token_hash=sha256_hex(access),
            expires_at=now + timedelta(seconds=ACCESS_SECONDS),
        )
    )
    db.add(
        OAuthToken(
            grant_id=grant.id,
            kind="refresh",
            token_hash=sha256_hex(refresh),
            expires_at=now + timedelta(days=REFRESH_DAYS),
        )
    )
    db.flush()
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ACCESS_SECONDS,
        "refresh_token": refresh,
        "scope": grant.scope,
    }


INVALID_GRANT = "The code or refresh token is invalid, expired or already used. Sign in again."


def exchange(db: Session, form: dict[str, str], caller: str = "") -> dict[str, Any]:
    """``POST /oauth/token``: a code for tokens, or a refresh token for new ones. ``caller``: the address (or IPv6
    /64) it came from, compared when a refresh token comes back within the grace period."""
    if not enabled():
        raise OAuthError(400, "invalid_request", "Sign-in is not offered on this server.")
    kind = form.get("grant_type")
    if kind == "authorization_code":
        return _from_code(db, form)
    if kind == "refresh_token":
        return _from_refresh(db, form, caller)
    raise OAuthError(400, "unsupported_grant_type", "Only authorization_code and refresh_token are offered.")


def _same_resource(form: dict[str, str], expected: str) -> bool:
    """Issued for this server's address as it is now (a moved server ends old sign-ins), and asked for it."""
    given = form.get("resource")
    return expected == resource() and (given is None or given.rstrip("/") == expected)


def _from_code(db: Session, form: dict[str, str]) -> dict[str, Any]:
    code = form.get("code", "")
    row = db.scalar(select(OAuthRequest).where(OAuthRequest.code_hash == sha256_hex(code)).with_for_update())
    if row is None or row.decision != "allowed" or row.user_id is None:
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    now = clock.now()
    if row.exchanged_at is not None:  # a code used twice: whoever holds it may not be the app (RFC 6749 §4.1.2)
        if row.grant_id is not None:
            end_grant(db, row.grant_id, "code_reused", None)
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    client = db.get(OAuthClient, row.client_row_id)
    redirect = form.get("redirect_uri")
    if (
        client is None
        or client.blocked_at is not None  # blocked while the learner was on the page (OG6)
        or blocked_host(db, row.redirect_uri) is not None
        or row.code_expires_at is None
        or row.code_expires_at <= now
        or form.get("client_id") != client.client_id
        or (redirect is not None and redirect != row.redirect_uri)
        or not _same_resource(form, row.resource)
        or not _pkce_ok(form.get("code_verifier", ""), row.code_challenge)
    ):
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    user = db.get(User, row.user_id)
    if user is None or user.suspended_at is not None or user.deleted_at is not None:
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    who = asking(client, row.redirect_uri)
    grant = OAuthGrant(
        user_id=user.id,
        client_row_id=client.id,
        assistant=who.assistant,
        client_name=who.name[:100],
        return_host=who.return_host,
        resource=row.resource,
        scope=row.scope,
    )
    db.add(grant)
    db.flush()
    row.exchanged_at = now
    row.grant_id = grant.id
    client.last_used_at = now
    # The same app signing in again for the same learner (Claude after its connector was added again) replaces the
    # earlier sign-in rather than leaving it running: an app reached through the internet (one connector per
    # learner), or a registered app (Codex registers once per computer). A published metadata address on this
    # computer is the same client_id on every computer (every Claude Code), so there both stay (2026-12-08) and the
    # one not used for 30 days ends by itself.
    if client.kind == "registered" or not who.on_this_computer:
        earlier = select(OAuthGrant.id).where(
            OAuthGrant.user_id == user.id,
            OAuthGrant.client_row_id == client.id,
            OAuthGrant.ended_at.is_(None),
            OAuthGrant.id != grant.id,
        )
        for gid in db.scalars(earlier).all():
            end_grant(db, gid, "replaced", None)
    audit(
        db,
        actor_id=user.id,
        action="connector.signed_in",
        target_type="oauth_grant",
        target_id=grant.id,
        details={
            "assistant": grant.assistant,
            "name": grant.client_name,
            "return_host": grant.return_host,
            "verified": who.known,
        },
    )
    return _issue(db, grant)


def verified(grant: OAuthGrant, client_id: str | None) -> bool:
    """Whether RecallSpring knows the app behind a sign-in (the same rule as ``asking``'s ``known``, from what the
    sign-in keeps): a documented callback of Claude or ChatGPT, or Claude Code's published metadata address. Any
    other app only named itself."""
    if grant.return_host:
        return grant.assistant in ("claude", "chatgpt")
    return client_id == CLAUDE_CODE_CLIENT


def client_ids(db: Session, grants: list[OAuthGrant]) -> dict[uuid.UUID, str]:
    rows = db.execute(
        select(OAuthClient.id, OAuthClient.client_id).where(OAuthClient.id.in_({g.client_row_id for g in grants}))
    )
    return {row_id: client_id for row_id, client_id in rows}


def _first_use(token_hash: str) -> str | None:
    """Which caller used a refresh token first, if that was within the grace period (in memory)."""
    with _memory_lock:
        entry = _refreshed.get(token_hash)
    if entry is None or time.monotonic() - entry[0] > REFRESH_GRACE_SECONDS:
        return None
    return entry[1]


def _remember_use(token_hash: str, caller: str) -> None:
    with _memory_lock:
        now = time.monotonic()
        _refreshed[token_hash] = (now, caller)
        if len(_refreshed) > REFRESHED_MAX:  # older than the grace period: no longer needed
            for key in [k for k, (at, _) in _refreshed.items() if now - at > REFRESH_GRACE_SECONDS]:
                del _refreshed[key]
        while len(_refreshed) > REFRESHED_MAX:
            _refreshed.pop(next(iter(_refreshed)))


def _from_refresh(db: Session, form: dict[str, str], caller: str = "") -> dict[str, Any]:
    raw = form.get("refresh_token", "")
    token = db.scalar(
        select(OAuthToken)
        .where(OAuthToken.token_hash == sha256_hex(raw), OAuthToken.kind == "refresh")
        .with_for_update()
    )
    if token is None:
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    grant = db.get(OAuthGrant, token.grant_id, with_for_update=True)
    if grant is None or grant.ended_at is not None:
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    holder = db.get(OAuthClient, grant.client_row_id)
    if holder is None or client_blocked(db, holder):  # a block ends sign-ins; this is the second lock (OG6)
        end_grant(db, grant.id, "app_blocked", None)
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    now = clock.now()
    if token.used_at is not None:  # used twice: one of the two copies may have been stolen (OAuth 2.1 §4.3.1)
        first = _first_use(token.token_hash)
        if now - token.used_at > timedelta(seconds=REFRESH_GRACE_SECONDS):
            end_grant(db, grant.id, "refresh_reused", None)
        elif first is not None and caller and first != caller:
            # Within seconds, but from another address than the first use (2026-12-08): someone may have used a copy
            # just before the app's own refresh. The sign-in ends; the learner signs in again.
            end_grant(db, grant.id, "refresh_reused_elsewhere", None)
        else:
            # Within a few seconds from the same address it is an app that retried (decided after the review of
            # 2026-12-07): refused, but the sign-in and the first answer's tokens keep working. History shows it.
            audit(
                db,
                actor_id=grant.user_id,
                action="connector.sign_in_token_reused",
                target_type="oauth_grant",
                target_id=grant.id,
                details={"assistant": grant.assistant, "name": grant.client_name},
            )
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    client = db.get(OAuthClient, grant.client_row_id)
    user = db.get(User, grant.user_id)
    if (
        token.expires_at <= now
        or client is None
        or form.get("client_id") != client.client_id
        or not _same_resource(form, grant.resource)
        or user is None
        or user.suspended_at is not None
        or user.deleted_at is not None
    ):
        raise OAuthError(400, "invalid_grant", INVALID_GRANT)
    token.used_at = now
    _remember_use(token.token_hash, caller)
    return _issue(db, grant)


@dataclass(frozen=True)
class Access:
    grant: OAuthGrant
    expires_at: datetime


def check_access(db: Session, raw: str) -> Access | None:
    """The sign-in behind an access token, if it is valid now and was issued for this server's ``/mcp``."""
    if not raw.startswith(ACCESS_PREFIX) or not enabled():
        return None
    token = db.scalar(select(OAuthToken).where(OAuthToken.token_hash == sha256_hex(raw), OAuthToken.kind == "access"))
    if token is None or token.expires_at <= clock.now():
        return None
    grant = db.get(OAuthGrant, token.grant_id)
    if grant is None or grant.ended_at is not None or grant.resource != resource():
        return None
    return Access(grant=grant, expires_at=token.expires_at)


def revoke(db: Session, form: dict[str, str]) -> None:
    """``POST /oauth/revoke`` (RFC 7009): the app signs out. A refresh or access token of the app's own sign-in
    ends that sign-in; anything else is answered the same way (200), so the answer tells nothing about a token."""
    raw = form.get("token", "")
    if not raw.startswith((ACCESS_PREFIX, REFRESH_PREFIX)) or not enabled():
        return
    token = db.scalar(select(OAuthToken).where(OAuthToken.token_hash == sha256_hex(raw)))
    if token is None:
        return
    grant = db.get(OAuthGrant, token.grant_id)
    client = db.get(OAuthClient, grant.client_row_id) if grant is not None else None
    if grant is None or client is None or form.get("client_id") != client.client_id:
        return
    end_grant(db, grant.id, "app_signed_out", None)


# ---------------------------------------------------------------- ending sign-ins


def end_grant(db: Session, grant_id: uuid.UUID, reason: str, request_id: str | None) -> bool:
    grant = db.get(OAuthGrant, grant_id, with_for_update=True)
    if grant is None or grant.ended_at is not None:
        return False
    grant.ended_at = clock.now()
    grant.end_reason = reason
    audit(
        db,
        actor_id=grant.user_id,
        action="connector.sign_in_ended",
        target_type="oauth_grant",
        target_id=grant.id,
        details={"assistant": grant.assistant, "name": grant.client_name, "reason": reason},
        request_id=request_id,
    )
    return True


def end_grants(
    db: Session, user_id: uuid.UUID, reason: str, request_id: str | None = None, assistant: str | None = None
) -> int:
    """End every running sign-in of a learner (or of one assistant): Disconnect, a password change, suspension.
    A code allowed in the last minute and not yet exchanged is cancelled too, so it cannot make a new sign-in
    afterwards (any assistant's: a request does not know its assistant until the code is exchanged)."""
    db.execute(
        update(OAuthRequest)
        .where(
            OAuthRequest.user_id == user_id,
            OAuthRequest.decision == "allowed",
            OAuthRequest.exchanged_at.is_(None),
            OAuthRequest.code_hash.is_not(None),
        )
        .values(code_hash=None, code_expires_at=None)
    )
    query = select(OAuthGrant.id).where(OAuthGrant.user_id == user_id, OAuthGrant.ended_at.is_(None))
    if assistant is not None:
        query = query.where(OAuthGrant.assistant == assistant)
    return sum(end_grant(db, gid, reason, request_id) for gid in db.scalars(query).all())


def running_grants(db: Session, user_id: uuid.UUID) -> list[OAuthGrant]:
    """Sign-ins that still work: not ended, for this server's address, with a refresh token that can still be used."""
    if not enabled():
        return []
    live = exists().where(
        OAuthToken.grant_id == OAuthGrant.id,
        OAuthToken.kind == "refresh",
        OAuthToken.used_at.is_(None),
        OAuthToken.expires_at > clock.now(),
    )
    return list(
        db.scalars(
            select(OAuthGrant)
            .where(
                OAuthGrant.user_id == user_id,
                OAuthGrant.ended_at.is_(None),
                OAuthGrant.resource == resource(),
                live,
            )
            .order_by(OAuthGrant.created_at)
        )
    )


def ended_by_operator(db: Session, user_id: uuid.UUID) -> list[OAuthGrant]:
    """Sign-ins of this learner that the operator ended or blocked (OG6), while it still matters: a blocked app
    stays listed while it is blocked; an ended one until the learner signs in with that assistant again."""
    if not enabled():
        return []
    ended = db.scalars(
        select(OAuthGrant)
        .where(
            OAuthGrant.user_id == user_id,
            OAuthGrant.end_reason.in_(("operator_ended", "app_blocked")),
            OAuthGrant.ended_at > clock.now() - timedelta(days=REFRESH_DAYS),
        )
        .order_by(OAuthGrant.ended_at.desc())
    ).all()
    running = running_grants(db, user_id)
    out: list[OAuthGrant] = []
    for g in ended:
        if any(r.assistant == g.assistant and r.created_at > g.ended_at for r in running):
            continue
        client = db.get(OAuthClient, g.client_row_id)
        if g.end_reason == "app_blocked" and (client is None or not client_blocked(db, client)):
            continue
        if any(o.client_row_id == g.client_row_id for o in out):
            continue
        out.append(g)
    return out


def tidy(db: Session) -> dict[str, int]:
    """Worker, with the purge: old requests and tokens go; sign-ins without a usable refresh token end ("unused",
    30 days) and sign-ins for an earlier server address end ("address_changed"); ended ones are kept 30 days for
    History's details, then removed. An app that never started a sign-in goes after a day; one that did keeps its
    registration a year after its last use, because the app keeps its client_id and cannot learn it was forgotten."""
    now = clock.now()
    day_ago = now - timedelta(days=1)
    done = {
        "requests": db.execute(delete(OAuthRequest).where(OAuthRequest.expires_at < day_ago)).rowcount or 0,
        "tokens": db.execute(delete(OAuthToken).where(OAuthToken.expires_at < day_ago)).rowcount or 0,
    }
    live = exists().where(
        OAuthToken.grant_id == OAuthGrant.id,
        OAuthToken.kind == "refresh",
        OAuthToken.used_at.is_(None),
        OAuthToken.expires_at > now,
    )
    stale = db.scalars(select(OAuthGrant.id).where(OAuthGrant.ended_at.is_(None), ~live)).all()
    done["ended"] = sum(end_grant(db, gid, "unused", None) for gid in stale)
    if enabled():
        moved = select(OAuthGrant.id).where(OAuthGrant.ended_at.is_(None), OAuthGrant.resource != resource())
        done["ended"] += sum(end_grant(db, gid, "address_changed", None) for gid in db.scalars(moved).all())
    done["grants"] = (
        db.execute(delete(OAuthGrant).where(OAuthGrant.ended_at < now - timedelta(days=REFRESH_DAYS))).rowcount or 0
    )
    used = exists().where(OAuthGrant.client_row_id == OAuthClient.id)
    asked = exists().where(OAuthRequest.client_row_id == OAuthClient.id)
    never_started = OAuthClient.last_used_at.is_(None) & (
        func.coalesce(OAuthClient.fetched_at, OAuthClient.created_at) < now - timedelta(hours=UNSTARTED_HOURS)
    )
    long_unused = OAuthClient.last_used_at < now - timedelta(days=KEEP_CLIENT_DAYS)
    kept = OAuthClient.blocked_at.is_not(None)  # a blocked app stays, or its block would be forgotten (OG6)
    done["clients"] = (
        db.execute(delete(OAuthClient).where(~used, ~asked, ~kept, never_started | long_unused)).rowcount or 0
    )
    return done


def forget_client_cache(db: Session) -> None:
    """Tests: read every metadata document again."""
    db.execute(update(OAuthClient).values(fetched_at=None))
