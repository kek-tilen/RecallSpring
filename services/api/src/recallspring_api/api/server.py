"""Settings › Server: how full the server is, invitations and accounts (ADR-016 §1 and §3a). Operator only.

Links (invitations, sign-in links) are returned once, as a code the web page puts after ``#`` in a link; a replay of
the same request returns ``code: null``, so the code is never stored with the idempotency record.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..models import User
from ..schemas import AccountDeleteIn
from ..services import accounts, passkeys
from ..services.operators import require_operator

router = APIRouter(prefix="/server", tags=["server"])

WHAT = "invitations and accounts"


class InvitationIn(BaseModel):
    note: str | None = Field(default=None, max_length=120)


def _operator(ctx: Ctx) -> Ctx:
    require_operator(ctx.user, WHAT)
    return ctx


@router.get("")
def server(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return accounts.server_view(db)


@router.get("/invitations")
def invitations(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return {"items": accounts.list_invitations(db)}


@router.post("/invitations", status_code=201)
def create_invitation(
    payload: InvitationIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    _operator(ctx)
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    operator = db.merge(ctx.user)
    row, code = accounts.create_invitation(db, operator, payload.note, ctx.request_id)
    view = accounts.invitation_view(row, None)
    return commit_with_response(db, ctx, payload, 201, {**view, "code": code}, stored_body={**view, "code": None})


@router.post("/invitations/{invitation_id}/withdraw")
def withdraw_invitation(
    invitation_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _operator(ctx)
    row = accounts.withdraw_invitation(db, ctx.user, invitation_id, ctx.request_id)
    db.commit()
    return accounts.invitation_view(row, None)


@router.get("/accounts")
def account_list(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    return {"items": accounts.list_accounts(db)}


def _account(db: Session, user: User) -> dict[str, Any]:
    return next(a for a in accounts.list_accounts(db) if a["id"] == str(user.id))


@router.post("/accounts/{user_id}/suspend")
def suspend(user_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    user = accounts.suspend(db, ctx.user, user_id, ctx.request_id)
    db.commit()
    return _account(db, user)


@router.post("/accounts/{user_id}/resume")
def resume(user_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx)
    user = accounts.resume(db, ctx.user, user_id, ctx.request_id)
    db.commit()
    return _account(db, user)


@router.post("/accounts/{user_id}/delete", status_code=204)
def delete_account(
    user_id: uuid.UUID, payload: AccountDeleteIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> None:
    """Delete a learner's account: the operator confirmed it is them and types the account's sign-in name. The
    account is shut out at once and removed by the worker within minutes (ADR-016 §2)."""
    _operator(ctx)
    passkeys.require_confirmed(ctx.session)
    accounts.delete_account(db, ctx.user, user_id, payload.username, ctx.request_id)
    db.commit()


@router.post("/accounts/{user_id}/sign-in-link", status_code=201)
def sign_in_link(user_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    _operator(ctx)
    if replay := replay_if_seen(db, ctx, None):
        return replay
    row, code = accounts.create_sign_in_link(db, ctx.user, user_id, ctx.request_id)
    view = {"user_id": str(row.user_id), "expires_at": row.expires_at.isoformat()}
    return commit_with_response(db, ctx, None, 201, {**view, "code": code}, stored_body={**view, "code": None})
