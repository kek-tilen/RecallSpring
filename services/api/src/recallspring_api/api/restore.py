"""Restore from a backup on request, and alerts to the operator's phone (2026-12-08).

Learner: ``/settings/restore-requests`` (ask, see the state, withdraw while it is *Sent*, dismiss a closed one).
Operator: ``/server/restore-requests`` (the list, *In progress*, *Not possible* with a note) and ``/server/alerts``.
The restore itself is only the ``recallspring restore-learner`` command (the recovery key never goes through a
browser). Web session only: no assistant tool reaches any of this.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..services import alerts, restore_requests
from ..services.operators import require_operator

router = APIRouter(tags=["restore"])


class RestoreRequestIn(BaseModel):
    scope: Literal["course", "everything"]
    course_name: str | None = Field(default=None, max_length=400)
    when: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=1000)
    deleted_on_purpose: bool = False


class NotPossibleIn(BaseModel):
    note: str = Field(max_length=1000)


class AlertsIn(BaseModel):
    url: str | None = Field(default=None, max_length=1000)
    on: dict[str, bool] | None = None
    remove: bool = False


# ---------------------------------------------------------------- the learner


@router.get("/settings/restore-requests")
def my_requests(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return restore_requests.mine(db, ctx.user)


@router.post("/settings/restore-requests", status_code=201)
def ask(payload: RestoreRequestIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    """Ask the operator to restore one course, or everything missing, from a backup. One open request at a time."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    user = db.merge(ctx.user)
    restore_requests.create(
        db,
        user,
        payload.scope,
        payload.course_name,
        payload.when,
        payload.note,
        payload.deleted_on_purpose,
        ctx.request_id,
    )
    response = commit_with_response(db, ctx, payload, 201, restore_requests.mine(db, user))
    alerts.send("restore_request")  # after the commit: never names the learner or the course
    return response


@router.post("/settings/restore-requests/{restore_request_id}/withdraw")
def withdraw(
    restore_request_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    restore_requests.withdraw(db, ctx.user, restore_request_id, ctx.request_id)
    db.commit()
    return restore_requests.mine(db, ctx.user)


@router.post("/settings/restore-requests/{restore_request_id}/dismiss")
def dismiss(
    restore_request_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    restore_requests.dismiss(db, ctx.user, restore_request_id)
    db.commit()
    return restore_requests.mine(db, ctx.user)


# ---------------------------------------------------------------- the operator


def _operator(ctx: Ctx, what: str) -> None:
    require_operator(ctx.user, what)


@router.get("/server/restore-requests")
def requests_for_operator(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    _operator(ctx, "restore requests")
    return restore_requests.for_operator(db)


@router.post("/server/restore-requests/{restore_request_id}/in-progress")
def mark_in_progress(
    restore_request_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _operator(ctx, "restore requests")
    restore_requests.start(db, ctx.user, restore_request_id, ctx.request_id)
    db.commit()
    return restore_requests.for_operator(db)


@router.post("/server/restore-requests/{restore_request_id}/not-possible")
def mark_not_possible(
    restore_request_id: uuid.UUID, payload: NotPossibleIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _operator(ctx, "restore requests")
    restore_requests.not_possible(db, ctx.user, restore_request_id, payload.note, ctx.request_id)
    db.commit()
    return restore_requests.for_operator(db)


@router.get("/server/alerts")
def alert_settings(ctx: Ctx = Depends(current_ctx)) -> dict[str, Any]:
    _operator(ctx, "alerts")
    return alerts.view()


@router.put("/server/alerts")
def change_alerts(payload: AlertsIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Set or replace the address (stored as a secret, never shown again), turn alerts on or off, or remove it."""
    _operator(ctx, "alerts")
    view = alerts.change(db, ctx.user, payload.url, payload.on, payload.remove, ctx.request_id)
    db.commit()
    return view


@router.post("/server/alerts/test")
def test_alert(ctx: Ctx = Depends(csrf_ctx)) -> dict[str, Any]:
    _operator(ctx, "alerts")
    alerts.send_test()
    return {"sent": True, **alerts.view()}
