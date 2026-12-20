"""Export: everything of one learner as plain files (services/exports.py).

Making one and downloading it need the password or a passkey again (2026-12-20): the ZIP holds everything in one
place, so a session left open on somebody else's computer must not be enough to take it. A suspended learner may too
(``leaving_ctx``)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, leaving_ctx, leaving_write_ctx, replay_if_seen
from ..services import exports, passkeys
from ..services.export_data import ALL_PARTS

router = APIRouter(tags=["export"])


class ExportIn(BaseModel):
    course_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    material: bool = True
    notes: bool = True
    answers: bool = True
    chats: bool = True
    activity: bool = Field(default=True, description="Focus blocks; with an export of everything also History")
    account: bool = Field(default=True, description="settings and connections; only in an export of everything")
    deleted: bool = Field(default=False, description="also what waits in Recently deleted")
    destination: Literal["download", "drive"] = "download"


@router.get("/exports")
def export_view(ctx: Ctx = Depends(leaving_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return exports.view(db, ctx.user)


@router.post("/exports", status_code=202)
def make_export(
    payload: ExportIn, ctx: WriteCtx = Depends(leaving_write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    if replayed := replay_if_seen(db, ctx, payload):
        return replayed
    passkeys.require_confirmed(ctx.session)
    exports.create(
        db,
        ctx.user,
        course_ids=payload.course_ids,
        parts=[p for p in ALL_PARTS if getattr(payload, p)],
        with_deleted=payload.deleted,
        destination=payload.destination,
        request_id=ctx.request_id,
    )
    db.flush()
    return commit_with_response(db, ctx, payload, 202, exports.view(db, ctx.user))


@router.post("/exports/{export_id}/cancel")
def cancel_export(
    export_id: uuid.UUID, ctx: WriteCtx = Depends(leaving_write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    if replayed := replay_if_seen(db, ctx, None):
        return replayed
    exports.cancel(db, ctx.user, export_id)
    db.flush()
    return commit_with_response(db, ctx, None, 200, exports.view(db, ctx.user))


@router.get("/exports/{export_id}/download")
def download_export(
    export_id: uuid.UUID, ctx: Ctx = Depends(leaving_ctx), db: Session = Depends(get_db)
) -> FileResponse:
    row = exports.owned(db, ctx.user, export_id)
    passkeys.require_confirmed(ctx.session)
    path = exports.mark_downloaded(db, ctx.user, row, ctx.request_id)
    name = exports.file_name(row)
    db.commit()
    return FileResponse(
        path,
        media_type="application/zip",
        filename=name,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )
