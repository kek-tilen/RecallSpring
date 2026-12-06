"""Changes an assistant proposed, confirmed by the learner in the app (Today › Waiting for your OK, 2026-12-06)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .. import clock
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, current_ctx, replay_if_seen, write_ctx
from ..schemas import ProposalConfirmIn
from ..services import proposals as svc

router = APIRouter(tags=["proposals"])


@router.get("/proposals")
def waiting(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Changes an assistant proposed that wait for the learner's OK (expire after 24 hours)."""
    return svc.waiting(db, ctx.user, clock.now())


@router.get("/proposals/recent")
def recent(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Confirmed changes that can still be undone (History, 30 days)."""
    return svc.recent(db, ctx.user, clock.now())


@router.get("/proposals/{proposal_id}")
def one(proposal_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return svc.view(db, svc.owned_proposal(db, ctx.user, proposal_id), clock.now())


@router.post("/proposals/{proposal_id}/confirm")
def confirm(
    proposal_id: uuid.UUID,
    payload: ProposalConfirmIn,
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """The learner's OK: every item is checked again; anything changed makes it stale and nothing is done."""
    key = {"confirm": str(proposal_id), **payload.model_dump()}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    p = svc.owned_proposal(db, ctx.user, proposal_id, lock=True)
    now = clock.now()
    svc.confirm(db, ctx.user, p, now, ctx.request_id, payload.confirm_title)
    db.flush()
    return commit_with_response(db, ctx, key, 200, svc.view(db, p, now))


@router.post("/proposals/{proposal_id}/decline")
def decline(proposal_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    key = {"decline": str(proposal_id)}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    p = svc.owned_proposal(db, ctx.user, proposal_id, lock=True)
    now = clock.now()
    svc.decline(db, ctx.user, p, now, ctx.request_id)
    db.flush()
    return commit_with_response(db, ctx, key, 200, svc.view(db, p, now))


@router.post("/proposals/{proposal_id}/undo")
def undo(proposal_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    key = {"undo": str(proposal_id)}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    p = svc.owned_proposal(db, ctx.user, proposal_id, lock=True)
    now = clock.now()
    svc.undo(db, ctx.user, p, now, ctx.request_id)
    return commit_with_response(db, ctx, key, 200, svc.view(db, p, now))
