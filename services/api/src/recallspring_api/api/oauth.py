"""Assistants sign in (OAuth, ADR-016 §9, 2026-12-07): the addresses an app calls, and the sign-in page's API.

``root_router`` sits at the server's root, where the MCP authorization specification expects it:
``/.well-known/oauth-protected-resource[/mcp]``, ``/.well-known/oauth-authorization-server``, ``/oauth/authorize``
(a redirect to the web page ``/oauth/consent``), ``/oauth/token``, ``/oauth/revoke`` and ``/oauth/register``.
They answer in OAuth's own JSON (``error``, ``error_description``), never with the web app, and only when sign-in is
offered (``RS_REMOTE_URL`` set, https or this computer); otherwise 404.

``router`` (under ``/api/v1``) serves the page: what the app asks, and the learner's Allow or Cancel, with the
learner's session and CSRF token like every other change. The request id travels in the body, not the address.
"""

from __future__ import annotations

import ipaddress
import json
import uuid
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..models import OAuthGrant
from ..security import LoginRateLimiter
from ..services import assistant_ranges, oauth, oauth_apps

root_router = APIRouter(include_in_schema=False)
router = APIRouter(tags=["oauth"])

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

# Per address (ADR-016 §9): reading an app's metadata and registering cost the server something, so a caller
# cannot make it do either without end. In-process like the sign-in limiter (one API process per server). An IPv6
# caller counts by its /64 (one connection's addresses). Each caller has its own share of what is stored (open
# requests, registrations made); the server-wide day's registrations count only ones that were made and are a last
# resort far above any one caller's share (2026-12-08).
_LIMITS: dict[str, tuple[int, int]] = {
    "authorize": (60, 60),  # requests, answered or not
    "authorize_open": (20, 600),  # sign-in requests started (each waits up to 10 minutes for the learner)
    "token": (120, 60),
    "register": (20, 3600),  # attempts
    "register_made": (20, 86_400),  # registrations made, per caller
    "register_all": (5000, 86_400),  # registrations made, server-wide
}
# OG3 (2026-12-10): Claude's and ChatGPT's servers call from a few addresses for every learner who connects them, so
# a provider counts as one caller (``caller``) with these larger shares. Registrations count here only when every
# return address is that provider's own callback; anything else from its range has the ordinary share.
_PROVIDER_LIMITS: dict[str, tuple[int, int]] = {
    "token": (1200, 60),
    "register": (200, 3600),
    "register_made": (1000, 86_400),
}
_PROVIDER_ASSISTANT = {"anthropic": "claude", "openai": "chatgpt"}
SWEEP_KEYS = 10_000  # past this many remembered callers, keys without recent requests are forgotten
_limiters: dict[str, LoginRateLimiter] = {}


def reset_limits() -> None:
    """Tests: start with nothing counted."""
    _limiters.clear()
    oauth.reset_memory()
    assistant_ranges.forget()


def caller(request: Request) -> str:
    """The caller as the limits count it: a provider's published range as that provider (``provider:anthropic``,
    ``provider:openai``), otherwise IPv4 as is and IPv6 by its /64."""
    host = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if provider := assistant_ranges.provider_of(address):
        return f"provider:{provider}"
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def is_provider(key: str) -> bool:
    return key.startswith("provider:") and key.removeprefix("provider:") in _PROVIDER_ASSISTANT


def _limiter(name: str, key: str = "") -> LoginRateLimiter:
    if is_provider(key) and name in _PROVIDER_LIMITS:
        limits, name = _PROVIDER_LIMITS[name], f"{name}@provider"
    else:
        limits = _LIMITS[name]
    limiter = _limiters.get(name)
    if limiter is None:
        limiter = _limiters[name] = LoginRateLimiter(*limits)
    if len(limiter) > SWEEP_KEYS:
        limiter.sweep()
    return limiter


def _blocked(request: Request, name: str, key: str | None = None) -> bool:
    key = key or caller(request)
    return _limiter(name, key).blocked(key)


def _count(request: Request, name: str, key: str | None = None) -> None:
    key = key or caller(request)
    _limiter(name, key).record_failure(key)  # counts what happened, not only failures


def _over(request: Request, name: str, key: str | None = None) -> bool:
    """Blocked, or else counted: every request counts."""
    if _blocked(request, name, key):
        return True
    _count(request, name, key)
    return False


def _too_many(description: str, seconds: int) -> JSONResponse:
    response = _oauth_error(429, "temporarily_unavailable", description)
    response.headers["Retry-After"] = str(seconds)
    return response


def _oauth_error(status: int, error: str, description: str) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status, headers=NO_STORE)


def _not_offered() -> JSONResponse:
    return JSONResponse(
        {"code": "not_found", "message": "Sign-in for assistants is not offered on this server."}, status_code=404
    )


# ---------------------------------------------------------------- metadata


@root_router.get("/.well-known/oauth-protected-resource")
@root_router.get("/.well-known/oauth-protected-resource/mcp")
def protected_resource() -> Response:
    if not oauth.enabled():
        return _not_offered()
    return JSONResponse(oauth.protected_resource_metadata())


@root_router.get("/.well-known/oauth-authorization-server")
def authorization_server() -> Response:
    if not oauth.enabled():
        return _not_offered()
    return JSONResponse(oauth.authorization_server_metadata())


@root_router.get("/.well-known/{rest:path}")
def other_well_known(rest: str) -> Response:
    """Anything else here is not the web app (Claude probes these addresses; a page with 200 confuses it)."""
    return JSONResponse({"code": "not_found", "message": "Not found."}, status_code=404)


# ---------------------------------------------------------------- the app's side


def _page(**params: str) -> RedirectResponse:
    return RedirectResponse("/oauth/consent?" + urlencode(params), status_code=302, headers=NO_STORE)


@root_router.get("/oauth/authorize")
def authorize(request: Request, db: Session = Depends(get_db)) -> Response:
    if not oauth.enabled():
        return _not_offered()
    if _over(request, "authorize") or _blocked(request, "authorize_open"):
        return _page(problem="busy")
    items = request.query_params.multi_items()
    params = dict(items)
    repeated = frozenset(k for k in params if sum(1 for name, _ in items if name == k) > 1)
    try:
        started = oauth.start(db, params, repeated=repeated, caller=caller(request))
    except oauth.PageError as exc:
        db.commit()  # a metadata document read is kept even when the request is refused
        return _page(problem=exc.reason.split(":", 1)[0])
    db.commit()
    if started.redirect is not None:
        return RedirectResponse(started.redirect, status_code=302, headers=NO_STORE)
    assert started.request_id is not None
    _count(request, "authorize_open")
    return _page(request=started.request_id)


@root_router.post("/oauth/token")
async def token(request: Request, db: Session = Depends(get_db)) -> Response:
    if not oauth.enabled():
        return _not_offered()
    if _over(request, "token"):
        return _too_many("Too many requests from this address; try again in a minute.", 60)
    form = await _form(request)
    if isinstance(form, Response):
        return form
    try:
        body = oauth.exchange(db, form, caller(request))
    except oauth.OAuthError as exc:
        db.commit()  # a reused code or refresh token ends its sign-in even though this request fails
        return _oauth_error(exc.status, exc.error, exc.description)
    db.commit()
    alert = None
    if form.get("grant_type") == "authorization_code":  # a new sign-in: the operator hears of unknown apps (OG6)
        alert = BackgroundTask(oauth_apps.alert_if_unknown, form.get("client_id", ""))
    return JSONResponse(body, headers=NO_STORE, background=alert)


async def _form(request: Request) -> dict[str, str] | Response:
    """The form of a token or revocation request; a parameter sent twice is refused (OAuth 2.1 §3.2)."""
    if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        return _oauth_error(400, "invalid_request", "Send the request form-encoded.")
    items = [(k, v) for k, v in (await request.form()).multi_items() if isinstance(v, str)]
    form = dict(items)
    if len(form) != len(items):
        return _oauth_error(400, "invalid_request", "A parameter was sent more than once.")
    return form


@root_router.post("/oauth/revoke")
async def revoke(request: Request, db: Session = Depends(get_db)) -> Response:
    """The app signs out (RFC 7009): its sign-in ends. Always 200 for a well-formed request."""
    if not oauth.enabled():
        return _not_offered()
    if _over(request, "token"):
        return _too_many("Too many requests from this address; try again in a minute.", 60)
    form = await _form(request)
    if isinstance(form, Response):
        return form
    oauth.revoke(db, form)
    db.commit()
    return Response(status_code=200, headers=NO_STORE)


@root_router.post("/oauth/register")
async def register(request: Request, db: Session = Depends(get_db)) -> Response:
    if not oauth.enabled():
        return _not_offered()
    who = caller(request)
    if _over(request, "register", who):
        return _too_many("Too many registrations from this address; try again later.", 3600)
    try:
        body: Any = json.loads(await request.body())
    except (ValueError, RecursionError):
        return _oauth_error(400, "invalid_client_metadata", "The registration must be JSON.")
    share = who if not is_provider(who) or _own_callbacks(who, body) else f"{who}:other"
    if _blocked(request, "register_made", share):
        return _too_many("Too many registrations from this address; try again later.", 3600)
    if _blocked(request, "register_all", "all"):
        return _too_many("This server takes no more registrations today; try again tomorrow.", 3600)
    try:
        answer = oauth.register(db, body)
    except oauth.OAuthError as exc:
        return _oauth_error(exc.status, exc.error, exc.description)
    db.commit()
    _count(request, "register_made", share)  # only registrations that were made fill the shares
    _count(request, "register_all", "all")
    return JSONResponse(answer, status_code=201, headers=NO_STORE)


def _own_callbacks(who: str, body: Any) -> bool:
    """Every return address of the registration is the calling provider's own documented callback."""
    uris = body.get("redirect_uris") if isinstance(body, dict) else None
    assistant = _PROVIDER_ASSISTANT[who.removeprefix("provider:")]
    return (
        isinstance(uris, list)
        and bool(uris)
        and all(isinstance(u, str) and oauth.known_callback(u) == assistant for u in uris)
    )


# ---------------------------------------------------------------- the sign-in page


class RequestIn(BaseModel):
    request: str = Field(min_length=1, max_length=100)


@router.post("/oauth/request")
def sign_in_request(payload: RequestIn, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> Any:
    """What the app asks for, for the page (read only)."""
    if ctx.session is None:
        raise ApiError(403, "web_only", "Only the web app can answer a sign-in request.")
    return oauth.request_view(db, payload.request, ctx.user)


def _decide(payload: RequestIn, ctx: Ctx, db: Session, allow: bool) -> dict[str, str]:
    if ctx.session is None:
        raise ApiError(403, "web_only", "Only the web app can answer a sign-in request.")
    to = oauth.decide(db, payload.request, ctx.user, allow, ctx.request_id)
    db.commit()
    return {"redirect_to": to}


@router.post("/oauth/request/allow")
def allow(payload: RequestIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, str]:
    return _decide(payload, ctx, db, True)


@router.post("/oauth/request/deny")
def deny(payload: RequestIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, str]:
    return _decide(payload, ctx, db, False)


# ---------------------------------------------------------------- Settings: end one sign-in


@router.post("/settings/connector/sign-ins/{grant_id}/end")
def end_sign_in(grant_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> Response:
    """Disconnect one sign-in (Settings › Assistants): its next request is refused. Grades and records stay."""
    if replay := replay_if_seen(db, ctx, None):
        return replay
    grant = db.get(OAuthGrant, grant_id)
    if grant is None or grant.user_id != ctx.user.id:
        raise ApiError(404, "not_found", "No such sign-in.")
    ended = oauth.end_grant(db, grant.id, "disconnected", ctx.request_id)
    db.flush()
    return commit_with_response(db, ctx, None, 200, {"id": str(grant.id), "ended": ended})
