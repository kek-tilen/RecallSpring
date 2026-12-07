"""Assistants sign in (OAuth, ADR-016 §9, 2026-12-07): the addresses an app calls, and the sign-in page's API.

``root_router`` sits at the server's root, where the MCP authorization specification expects it:
``/.well-known/oauth-protected-resource[/mcp]``, ``/.well-known/oauth-authorization-server``, ``/oauth/authorize``
(a redirect to the web page ``/oauth/consent``), ``/oauth/token`` and ``/oauth/register``. They answer in OAuth's
own JSON (``error``, ``error_description``), never with the web app, and only when the remote connector has an
address (``RS_REMOTE_URL``); otherwise 404.

``router`` (under ``/api/v1``) serves the page: what the app asks, and the learner's Allow or Cancel, with the
learner's session and CSRF token like every other change. The request id travels in the body, not the address.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..models import OAuthGrant
from ..security import LoginRateLimiter
from ..services import oauth

root_router = APIRouter(include_in_schema=False)
router = APIRouter(tags=["oauth"])

NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}

# Per address (ADR-016 §9): reading an app's metadata and registering cost the server something, so a caller
# cannot make it do either without end. In-process like the sign-in limiter (one API process per server).
_LIMITS: dict[str, tuple[int, int]] = {"authorize": (60, 60), "token": (120, 60), "register": (20, 3600)}
_limiters: dict[str, LoginRateLimiter] = {}


def reset_limits() -> None:
    """Tests: start with nothing counted."""
    _limiters.clear()


def _over(request: Request, name: str) -> bool:
    limiter = _limiters.get(name)
    if limiter is None:
        limiter = _limiters[name] = LoginRateLimiter(*_LIMITS[name])
    key = request.client.host if request.client else "unknown"
    if limiter.blocked(key):
        return True
    limiter.record_failure(key)  # every request counts, not only failures
    return False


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
    if _over(request, "authorize"):
        return _page(problem="busy")
    params = {k: v for k, v in request.query_params.items()}
    try:
        started = oauth.start(db, params)
    except oauth.PageError as exc:
        db.commit()  # a metadata document read is kept even when the request is refused
        return _page(problem=exc.reason.split(":", 1)[0])
    db.commit()
    if started.redirect is not None:
        return RedirectResponse(started.redirect, status_code=302, headers=NO_STORE)
    assert started.request_id is not None
    return _page(request=started.request_id)


@root_router.post("/oauth/token")
async def token(request: Request, db: Session = Depends(get_db)) -> Response:
    if not oauth.enabled():
        return _not_offered()
    if _over(request, "token"):
        return _oauth_error(429, "invalid_request", "Too many requests; try again in a minute.")
    if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        return _oauth_error(400, "invalid_request", "Send the request form-encoded.")
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    try:
        body = oauth.exchange(db, form)
    except oauth.OAuthError as exc:
        db.commit()  # a reused code or refresh token ends its sign-in even though this request fails
        return _oauth_error(exc.status, exc.error, exc.description)
    db.commit()
    return JSONResponse(body, headers=NO_STORE)


@root_router.post("/oauth/register")
async def register(request: Request, db: Session = Depends(get_db)) -> Response:
    if not oauth.enabled():
        return _not_offered()
    if _over(request, "register"):
        return _oauth_error(429, "invalid_request", "Too many registrations from this address; try again later.")
    try:
        body: Any = json.loads(await request.body())
    except ValueError:
        return _oauth_error(400, "invalid_client_metadata", "The registration must be JSON.")
    try:
        answer = oauth.register(db, body)
    except oauth.OAuthError as exc:
        return _oauth_error(exc.status, exc.error, exc.description)
    db.commit()
    return JSONResponse(answer, status_code=201, headers=NO_STORE)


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
