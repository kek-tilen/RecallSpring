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
within a minute; using it again ends the sign-in it made. A refresh token used twice ends its sign-in too.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from .. import clock
from ..ai import openai_compat
from ..config import get_settings
from ..models import OAuthClient, OAuthGrant, OAuthRequest, OAuthToken, User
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
REGISTERED_UNUSED_HOURS = 24  # a registration never used for a sign-in is removed after this long
MAX_METADATA_BYTES = 16_384
METADATA_TIMEOUT = 5.0
MAX_REDIRECT_URIS = 10
MAX_URI_CHARS = 2048

# Return addresses RecallSpring knows (2026-12-07). Claude's connector documentation names claude.ai's callback and
# says it may move to claude.com; ChatGPT's connectors return to chatgpt.com.
KNOWN_HOSTS: dict[str, str] = {"claude.ai": "claude", "claude.com": "claude", "chatgpt.com": "chatgpt"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
CLAUDE_CODE_CLIENT = "https://claude.ai/oauth/claude-code-client-metadata"
_NAME_HINTS = (("codex", "codex"), ("claude", "claude"), ("antigravity", "antigravity"), ("gemini", "antigravity"))
_VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # base64url of a SHA-256, no padding

# Tests replace this (httpx.MockTransport); None is the real network.
TRANSPORT: httpx.BaseTransport | None = None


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
    """This server's address (``RS_REMOTE_URL``); sign-in is offered only when the remote connector is."""
    url = get_settings().remote_url
    return url.rstrip("/") if url else None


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


def redirect_refusal(uri: Any) -> str | None:
    """Why a return address may not be registered, or None. https (on Cloud only the known hosts), or an app on the
    learner's own computer (http on loopback, any port). No fragment, no user name, no other scheme."""
    if not isinstance(uri, str) or not uri or len(uri) > MAX_URI_CHARS:
        return "a return address must be text of at most 2048 characters"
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
    if _cloud() and parts.hostname not in KNOWN_HOSTS:
        return "this server accepts sign-ins only from known assistants and apps on your own computer"
    return None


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
    assistant: str  # claude | codex | antigravity | chatgpt | other
    name: str  # shown on the page and in Settings
    known: bool  # RecallSpring knows the app (a known return host, or an assistant on this computer it names)
    on_this_computer: bool
    return_host: str  # "claude.ai"; "" for this computer


def asking(client: OAuthClient, redirect_uri: str) -> Asking:
    parts = urlsplit(redirect_uri)
    host = parts.hostname or ""
    if host in KNOWN_HOSTS:
        kind = KNOWN_HOSTS[host]
        return Asking(kind, assistants.name_of(kind), True, False, host)
    if _loopback(parts):
        lowered = client.client_name.lower()
        if client.client_id == CLAUDE_CODE_CLIENT:
            kind = "claude"
        else:
            kind = next((k for hint, k in _NAME_HINTS if hint in lowered), "other")
        name = assistants.name_of(kind) if kind != "other" else client.client_name
        return Asking(kind, name, kind != "other", True, "")
    return Asking("other", client.client_name, False, False, host)


# ---------------------------------------------------------------- clients


def _clean_name(value: Any, fallback: str) -> str:
    text = " ".join(str(value).split())[:100] if isinstance(value, str) else ""
    return text or fallback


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
    method = body.get("token_endpoint_auth_method", "none")
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        raise OAuthError(400, "invalid_client_metadata", "Only public clients (no secret) can register here.")
    grants = body.get("grant_types", ["authorization_code", "refresh_token"])
    if not isinstance(grants, list) or not set(grants) <= {"authorization_code", "refresh_token"}:
        raise OAuthError(400, "invalid_client_metadata", "Only authorization_code and refresh_token are offered.")
    types = body.get("response_types", ["code"])
    if not isinstance(types, list) or set(types) - {"code"}:
        raise OAuthError(400, "invalid_client_metadata", "Only the response type code is offered.")
    row = OAuthClient(
        client_id=CLIENT_PREFIX + secrets.token_urlsafe(24),
        kind="registered",
        client_name=_clean_name(body.get("client_name"), "An app"),
        redirect_uris=uris,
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


def _fetch_metadata(url: str) -> dict[str, Any]:
    """The app's client ID metadata document: small JSON, https, no redirects, a few seconds at most."""
    if why := _metadata_address_refusal(url):
        raise PageError(f"metadata_address:{why}")
    try:
        with (
            httpx.Client(transport=TRANSPORT, timeout=METADATA_TIMEOUT, follow_redirects=False) as client,
            client.stream("GET", url, headers={"Accept": "application/json"}) as response,
        ):
            if response.status_code != 200:
                raise PageError("metadata_unavailable")
            content = bytearray()
            for chunk in response.iter_bytes():
                content += chunk
                if len(content) > MAX_METADATA_BYTES:
                    raise PageError("metadata_too_large")
        doc = json.loads(bytes(content))
    except (httpx.HTTPError, ValueError) as exc:
        raise PageError("metadata_unavailable") from exc
    if not isinstance(doc, dict) or doc.get("client_id") != url:
        raise PageError("metadata_mismatch")
    if doc.get("token_endpoint_auth_method", "none") != "none":
        raise PageError("metadata_confidential")
    try:
        doc["redirect_uris"] = _check_redirects(doc.get("redirect_uris"))
    except OAuthError as exc:
        raise PageError("metadata_redirects") from exc
    return doc


def find_client(db: Session, client_id: str) -> OAuthClient | None:
    """A registered app, or a metadata app (read now when new or older than a day). None: unknown."""
    if not client_id or len(client_id) > 512:
        return None
    row = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
    if not client_id.startswith("https://"):
        return row if row is not None and row.kind == "registered" else None
    now = clock.now()
    if row is not None and row.fetched_at and now - row.fetched_at < timedelta(hours=METADATA_HOURS):
        return row
    doc = _fetch_metadata(client_id)
    if row is None:
        row = OAuthClient(client_id=client_id, kind="metadata", client_name="", redirect_uris=[])
        db.add(row)
    row.client_name = _clean_name(doc.get("client_name"), urlsplit(client_id).hostname or "An app")
    row.redirect_uris = doc["redirect_uris"]
    row.fetched_at = now
    db.flush()
    return row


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


def start(db: Session, params: dict[str, str]) -> Started:
    """``GET /oauth/authorize``. Problems with the app or its return address show RecallSpring's own page
    (``PageError``): the learner is never sent to an address that was not checked. Other problems go back to the
    app as OAuth errors."""
    if not enabled():
        raise PageError("not_offered")
    client = find_client(db, params.get("client_id", ""))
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
    state = params.get("state")

    def back(error: str, description: str) -> Started:
        return Started(redirect=_error_redirect(redirect_uri, error, description, state))

    if params.get("response_type") != "code":
        return back("unsupported_response_type", "Only response_type=code is offered.")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not _CHALLENGE.match(challenge):
        return back("invalid_request", "PKCE with code_challenge_method=S256 is required.")
    if state is not None and len(state) > 1024:
        return back("invalid_request", "state is too long.")
    scopes = set((params.get("scope") or SCOPE).split()) - {"offline_access"}
    if scopes - {SCOPE}:
        return back("invalid_scope", f"The only scope is {SCOPE}.")
    target = params.get("resource")
    if target is not None and target.rstrip("/") != resource():
        return back("invalid_target", f"The resource is {resource()}.")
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
    if not _VERIFIER.match(verifier):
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


def exchange(db: Session, form: dict[str, str]) -> dict[str, Any]:
    """``POST /oauth/token``: a code for tokens, or a refresh token for new ones."""
    if not enabled():
        raise OAuthError(400, "invalid_request", "Sign-in is not offered on this server.")
    kind = form.get("grant_type")
    if kind == "authorization_code":
        return _from_code(db, form)
    if kind == "refresh_token":
        return _from_refresh(db, form)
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
        row.code_expires_at is None
        or row.code_expires_at <= now
        or client is None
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
    audit(
        db,
        actor_id=user.id,
        action="connector.signed_in",
        target_type="oauth_grant",
        target_id=grant.id,
        details={"assistant": grant.assistant, "name": grant.client_name, "return_host": grant.return_host},
    )
    return _issue(db, grant)


def _from_refresh(db: Session, form: dict[str, str]) -> dict[str, Any]:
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
    now = clock.now()
    if token.used_at is not None:  # used twice: one of the two copies was stolen (OAuth 2.1 §4.3.1)
        end_grant(db, grant.id, "refresh_reused", None)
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
    """End every running sign-in of a learner (or of one assistant): Disconnect, a password change, suspension."""
    query = select(OAuthGrant.id).where(OAuthGrant.user_id == user_id, OAuthGrant.ended_at.is_(None))
    if assistant is not None:
        query = query.where(OAuthGrant.assistant == assistant)
    return sum(end_grant(db, gid, reason, request_id) for gid in db.scalars(query).all())


def running_grants(db: Session, user_id: uuid.UUID) -> list[OAuthGrant]:
    """Sign-ins that still work: not ended and with a refresh token that can still be used."""
    live = exists().where(
        OAuthToken.grant_id == OAuthGrant.id,
        OAuthToken.kind == "refresh",
        OAuthToken.used_at.is_(None),
        OAuthToken.expires_at > clock.now(),
    )
    return list(
        db.scalars(
            select(OAuthGrant)
            .where(OAuthGrant.user_id == user_id, OAuthGrant.ended_at.is_(None), live)
            .order_by(OAuthGrant.created_at)
        )
    )


def tidy(db: Session) -> dict[str, int]:
    """Worker, with the purge: old requests and tokens go, unused registrations go, sign-ins without a usable refresh
    token end ("unused", 30 days), and ended ones are kept 30 days for History's details, then removed."""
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
    done["grants"] = (
        db.execute(delete(OAuthGrant).where(OAuthGrant.ended_at < now - timedelta(days=REFRESH_DAYS))).rowcount or 0
    )
    used = exists().where(OAuthGrant.client_row_id == OAuthClient.id)
    asked = exists().where(OAuthRequest.client_row_id == OAuthClient.id)
    done["clients"] = (
        db.execute(
            delete(OAuthClient).where(
                OAuthClient.kind == "registered",
                OAuthClient.created_at < now - timedelta(hours=REGISTERED_UNUSED_HOURS),
                ~used,
                ~asked,
            )
        ).rowcount
        or 0
    )
    return done


def forget_client_cache(db: Session) -> None:
    """Tests: read every metadata document again."""
    db.execute(update(OAuthClient).values(fetched_at=None))
