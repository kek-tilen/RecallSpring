"""Settings › Server: how full the server is, invitations and accounts (ADR-016 §1 and §3a), and the apps that sign
in (OG6). Operator only.

Links (invitations, sign-in links) are returned once, as a code the web page puts after ``#`` in a link; a replay of
the same request returns ``code: null``, so the code is never stored with the idempotency record.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..models import InvitationRequest, OAuthClient, User
from ..services import (
    accounts,
    alerts,
    invitation_requests,
    mail,
    oauth,
    passkeys,
    second_step_removal,
    server_message,
    sign_up,
    suspension,
)
from ..services import oauth_apps as oauth_apps_service
from ..services.events import audit
from ..services.operators import require_operator

router = APIRouter(prefix="/server", tags=["server"])

WHAT = "invitations and accounts"


class InvitationIn(BaseModel):
    """``email``: RecallSpring sends the link. ``request_id``: an invitation request this answers; it is removed."""

    note: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, min_length=3, max_length=254)
    request_id: uuid.UUID | None = None


Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)]


class SuspendIn(BaseModel):
    """Why: the kind and what happened, in the operator's words. The learner reads both. ``closed``: nobody signs in,
    also not for an export (somebody else got into the account)."""

    ground: Literal["not_allowed", "content", "safety", "other"]
    reason: Reason
    closed: bool = False


class ResumeIn(BaseModel):
    """``new_password``: the old password and the passkeys stop working."""

    new_password: bool = False


class PlanDeletionIn(BaseModel):
    """``suspend``: needed while the account is not suspended yet."""

    username: str = Field(max_length=200)
    suspend: SuspendIn | None = None


class DeleteNowIn(BaseModel):
    """Why it does not wait 14 days. With ``law`` or ``safety`` also the ``reason`` the learner reads."""

    username: str = Field(max_length=200)
    why: Literal["asked", "law", "safety"]
    reason: Reason | None = None


class SignInLinkIn(BaseModel):
    """How the operator checked that the request came from the learner (kept in the audit, shown to the learner)."""

    checked: Literal["in_person", "known_channel", "other"]


def _operator(ctx: Ctx) -> Ctx:
    require_operator(ctx.user, WHAT)
    return ctx


@router.get("")
def server(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return {**accounts.server_view(db), "mail": mail.view(db, ctx.user.email)}


@router.post("/mail/test")
def test_mail(ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Send a test to the operator's own confirmed address, right now, and say what is wrong when it fails."""
    _operator(ctx)
    mail.require_ready()
    if ctx.user.email is None:
        raise ApiError(409, "email_needed", "Add your own email address first: Settings › Account & system › Sign-in.")
    mail.send_test(ctx.user.email)
    return {"sent": True}


@router.get("/invitations")
def invitations(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return {"items": accounts.list_invitations(db)}


@router.get("/invitation-requests")
def invitation_inbox(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    _operator(ctx)
    if get_settings().deployment != "cloud":
        return JSONResponse({"items": []}, headers={"Cache-Control": "no-store"})
    items = db.scalars(
        select(InvitationRequest)
        .where(InvitationRequest.created_at > invitation_requests.cutoff(clock.now()))
        .order_by(InvitationRequest.created_at, InvitationRequest.id)
    )
    return JSONResponse(
        {"items": [{"id": str(row.id), "email": row.email, "created_at": row.created_at.isoformat()} for row in items]},
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/invitation-requests/{invitation_request_id}", status_code=204)
def remove_invitation_request(
    invitation_request_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> None:
    _operator(ctx)
    invitation_requests.require_cloud()
    if invitation_requests.take(db, invitation_request_id) is not None:
        audit(db, actor_id=ctx.user.id, action="invite.request_removed", target_type="invitation_request")
    db.commit()


@router.post("/invitations", status_code=201)
def create_invitation(
    payload: InvitationIn,
    background: BackgroundTasks,
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    _operator(ctx)
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    operator = db.merge(ctx.user)
    request = db.get(InvitationRequest, payload.request_id) if payload.request_id is not None else None
    asked = request is not None and (payload.email or "").strip().lower() == request.email.lower()
    row, code = accounts.create_invitation(db, operator, payload.note, ctx.request_id, payload.email, asked=asked)
    if payload.request_id is not None:
        invitation_requests.take(db, payload.request_id)
    view = {**accounts.invitation_view(row, None), "mail": "waiting" if row.email else None}
    background.add_task(mail.deliver)
    stored = {**view, "email": None, "code": None}  # neither the link nor the address stays with the request
    return commit_with_response(db, ctx, payload, 201, {**view, "code": code}, stored_body=stored)


@router.post("/invitations/{invitation_id}/withdraw")
def withdraw_invitation(
    invitation_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _operator(ctx)
    row = accounts.withdraw_invitation(db, ctx.user, invitation_id, ctx.request_id)
    db.commit()
    return accounts.invitation_view(row, None)


class SignUpOpenIn(BaseModel):
    """How many accounts this server may have with open sign-up, and how many new ones in 24 hours."""

    total: int = Field(ge=1, le=sign_up.MAX_LIMIT)
    daily: int = Field(ge=1, le=sign_up.MAX_LIMIT)


@router.get("/sign-up")
def sign_up_state(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return sign_up.view(db)


@router.post("/sign-up/open")
def open_sign_up(payload: SignUpOpenIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Let anybody make an account, or change the limits. The operator confirms it is them first; RS_OPEN_SIGN_UP has
    to allow it and everything it needs has to work (services/sign_up.py)."""
    _operator(ctx)
    passkeys.require_confirmed(ctx.session)
    sign_up.open_up(db, ctx.user, payload.total, payload.daily, ctx.request_id)
    db.commit()
    return sign_up.view(db)


@router.post("/sign-up/close")
def close_sign_up(ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """At once and without confirming: closing is never the risky direction."""
    _operator(ctx)
    sign_up.close(db, ctx.user, ctx.request_id)
    db.commit()
    return sign_up.view(db)


class MessageIn(BaseModel):
    """A message to everybody on this server, in plain text, and for how many days Today shows it."""

    title: str = Field(min_length=1, max_length=server_message.MAX_TITLE)
    text: str = Field(min_length=1, max_length=server_message.MAX_TEXT)
    days: int = Field(default=7, ge=1, le=server_message.MAX_DAYS)


@router.get("/message")
def message_to_learners(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return server_message.view(db)


@router.post("/message")
def show_message(payload: MessageIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """It takes the place of the last one, also for those who closed that."""
    _operator(ctx)
    server_message.show(db, ctx.user, payload.title, payload.text, payload.days, ctx.request_id)
    db.commit()
    return server_message.view(db)


@router.post("/message/take-back")
def take_message_back(ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    server_message.take_back(db, ctx.user, ctx.request_id)
    db.commit()
    return server_message.view(db)


@router.get("/accounts")
def account_list(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return {"items": accounts.list_accounts(db)}


def _account(db: Session, user: User) -> dict[str, Any]:
    return next(a for a in accounts.list_accounts(db) if a["id"] == str(user.id))


@router.post("/accounts/{user_id}/suspend")
def suspend(
    user_id: uuid.UUID,
    payload: SuspendIn,
    background: BackgroundTasks,
    ctx: Ctx = Depends(csrf_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Signed out everywhere and every assistant disconnected at once; nothing is deleted. The learner is told why and
    can still export their data or delete the account, unless it is closed completely (services/suspension.py)."""
    _operator(ctx)
    user = suspension.suspend(db, ctx.user, user_id, payload.ground, payload.reason, payload.closed, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _account(db, user)


@router.post("/accounts/{user_id}/resume")
def resume(
    user_id: uuid.UUID,
    background: BackgroundTasks,
    payload: ResumeIn | None = None,
    ctx: Ctx = Depends(csrf_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """The account works again; a planned deletion ends too."""
    _operator(ctx)
    user = suspension.resume(db, ctx.user, user_id, bool(payload and payload.new_password), ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _account(db, user)


@router.post("/accounts/{user_id}/plan-deletion")
def plan_deletion(
    user_id: uuid.UUID,
    payload: PlanDeletionIn,
    background: BackgroundTasks,
    ctx: Ctx = Depends(csrf_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Delete a learner's account in 14 days: the operator confirmed it is them and types the account's sign-in name.
    It is suspended until then, and the learner is told now and 3 days before."""
    _operator(ctx)
    passkeys.require_confirmed(ctx.session)
    given = payload.suspend
    user = suspension.plan_deletion(
        db,
        ctx.user,
        user_id,
        payload.username,
        (given.ground, given.reason, given.closed) if given else None,
        ctx.request_id,
    )
    db.commit()
    background.add_task(mail.deliver)
    return _account(db, user)


@router.post("/accounts/{user_id}/keep")
def keep_account(
    user_id: uuid.UUID, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Take a planned deletion back; the account stays suspended."""
    _operator(ctx)
    user = suspension.keep(db, ctx.user, user_id, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _account(db, user)


@router.post("/accounts/{user_id}/delete", status_code=204)
def delete_account(
    user_id: uuid.UUID, payload: DeleteNowIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> None:
    """Delete a learner's account at once: the operator confirmed it is them, types the account's sign-in name and says
    why it does not wait 14 days. It is shut out now and removed by the worker within minutes (ADR-016 §2)."""
    _operator(ctx)
    passkeys.require_confirmed(ctx.session)
    accounts.delete_account(db, ctx.user, user_id, payload.username, payload.why, payload.reason, ctx.request_id)
    db.commit()


@router.post("/accounts/{user_id}/sign-in-link", status_code=201)
def sign_in_link(
    user_id: uuid.UUID,
    payload: SignInLinkIn,
    background: BackgroundTasks,
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """A link that sets a new password for a learner who cannot sign in. It gives control of the account, so the
    operator confirms it is them first (like deleting an account), the learner is told and can cancel it, and the
    operator's phone gets an alert (ADR-016 §1, 2026-12-18)."""
    _operator(ctx)
    passkeys.require_confirmed(ctx.session)
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    row, code = accounts.create_sign_in_link(db, ctx.user, user_id, payload.checked, ctx.request_id)
    view = {"user_id": str(row.user_id), "expires_at": row.expires_at.isoformat()}
    background.add_task(alerts.send, "sign_in_link")  # after the answer: never names the learner
    background.add_task(mail.deliver)
    return commit_with_response(db, ctx, payload, 201, {**view, "code": code}, stored_body={**view, "code": None})


@router.post("/accounts/{user_id}/second-step-removal", status_code=201)
def start_second_step_removal(
    user_id: uuid.UUID,
    payload: SignInLinkIn,
    background: BackgroundTasks,
    ctx: Ctx = Depends(csrf_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Take the second step off the account of a learner who lost their app, passkeys and recovery codes. It happens
    after 72 hours; until then the learner can stop it (services/second_step_removal.py)."""
    _operator(ctx)
    passkeys.require_confirmed(ctx.session)
    row = second_step_removal.start(db, ctx.user, user_id, payload.checked, ctx.request_id)
    db.commit()
    background.add_task(alerts.send, "second_step_removal")  # never names the learner
    background.add_task(mail.deliver)
    return {"user_id": str(row.user_id), "due_at": row.due_at.isoformat()}


@router.post("/accounts/{user_id}/second-step-removal/withdraw", status_code=204)
def withdraw_second_step_removal(
    user_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> None:
    _operator(ctx)
    second_step_removal.withdraw(db, ctx.user, user_id, ctx.request_id)
    db.commit()


# ---------------------------------------------------------------- apps that sign in (OG6, 2026-12-10)

APPS = "apps that sign in"


class AppGroupIn(BaseModel):
    group: str = Field(min_length=1, max_length=300)


class BlockAppIn(BaseModel):
    also_host: bool = False


class HostIn(BaseModel):
    host: str = Field(min_length=1, max_length=300)


@router.get("/oauth-apps")
def oauth_apps(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    require_operator(ctx.user, APPS)
    return oauth_apps_service.view(db)


@router.post("/oauth-apps/end")
def end_app_group(payload: AppGroupIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """End every sign-in of one group (an assistant, the learners' computers or one return host)."""
    require_operator(ctx.user, APPS)
    ended = oauth_apps_service.end_group(db, ctx.user.id, payload.group, ctx.request_id)
    db.commit()
    return {**oauth_apps_service.view(db), "ended": ended}


class BlockGroupIn(AppGroupIn):
    also_host: bool = False


@router.post("/oauth-apps/block")
def block_app_group(
    payload: BlockGroupIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Block every app of an app's group that is not a known assistant (``host:<host>``)."""
    require_operator(ctx.user, APPS)
    ended = oauth_apps_service.block_group(db, ctx.user.id, payload.group, payload.also_host, ctx.request_id)
    db.commit()
    return {**oauth_apps_service.view(db), "ended": ended}


@router.post("/oauth-apps/unblock")
def unblock_app_group(
    payload: AppGroupIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    require_operator(ctx.user, APPS)
    oauth_apps_service.unblock_group(db, ctx.user.id, payload.group, ctx.request_id)
    db.commit()
    return oauth_apps_service.view(db)


@router.post("/oauth-apps/clients/{client_row_id}/end")
def end_app(client_row_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    require_operator(ctx.user, APPS)
    ended = oauth_apps_service.end_client(db, ctx.user.id, client_row_id, ctx.request_id)
    db.commit()
    return {**oauth_apps_service.view(db), "ended": ended}


@router.post("/oauth-apps/clients/{client_row_id}/block")
def block_app(
    client_row_id: uuid.UUID, payload: BlockAppIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Block one app: no new sign-ins, its sign-ins end now. ``also_host`` blocks its return host too (not for
    Claude's and ChatGPT's)."""
    require_operator(ctx.user, APPS)
    ended = oauth_apps_service.block_client(db, ctx.user.id, client_row_id, ctx.request_id)
    if payload.also_host:
        client = db.get(OAuthClient, client_row_id)
        host = next((h for u in (client.redirect_uris if client else []) if (h := oauth.return_host(str(u)))), "")
        if host:
            ended += oauth_apps_service.block_host(db, ctx.user.id, host, ctx.request_id)
    db.commit()
    return {**oauth_apps_service.view(db), "ended": ended}


@router.post("/oauth-apps/clients/{client_row_id}/unblock")
def unblock_app(
    client_row_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    require_operator(ctx.user, APPS)
    oauth_apps_service.unblock_client(db, ctx.user.id, client_row_id, ctx.request_id)
    db.commit()
    return oauth_apps_service.view(db)


@router.post("/oauth-apps/blocked-hosts")
def block_host(payload: HostIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    require_operator(ctx.user, APPS)
    ended = oauth_apps_service.block_host(db, ctx.user.id, payload.host, ctx.request_id)
    db.commit()
    return {**oauth_apps_service.view(db), "ended": ended}


@router.post("/oauth-apps/blocked-hosts/unblock")
def unblock_host(payload: HostIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    require_operator(ctx.user, APPS)
    oauth_apps_service.unblock_host(db, ctx.user.id, payload.host, ctx.request_id)
    db.commit()
    return oauth_apps_service.view(db)
