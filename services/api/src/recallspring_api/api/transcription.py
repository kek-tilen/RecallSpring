"""Transcription (2026-12-04): the learner's requests, the server owner's transcribers, and the nodes' own routes.

Nodes authenticate with ``Authorization: Bearer rsn_…`` (a transcriber token, never a learner's session or connector
token) and can only lease pieces, fetch the audio of pieces leased to them and send their text back.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, current_ctx, replay_if_seen, write_ctx
from ..models import TranscriberNode
from ..services import transcription as svc

router = APIRouter(tags=["transcription"])

LANGUAGE = r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$"


class TranscribeIn(BaseModel):
    """``language`` null = detect it; the transcript is never translated."""

    language: str | None = Field(default=None, pattern=LANGUAGE)


class NodeIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class LeaseIn(BaseModel):
    batch: int = Field(default=1, ge=1, le=svc.MAX_BATCH)
    model: str | None = Field(default=None, max_length=60)
    device: Literal["cpu", "cuda", "other"] | None = None
    speed: float | None = Field(default=None, gt=0, le=1000)


class HeartbeatIn(BaseModel):
    piece_ids: list[uuid.UUID] = Field(max_length=svc.MAX_BATCH)


class Segment(BaseModel):
    start: float = Field(ge=0, le=3600)
    end: float = Field(ge=0, le=3600)
    text: str = Field(max_length=svc.MAX_SEGMENT_TEXT)


class ResultIn(BaseModel):
    segments: list[Segment] = Field(max_length=svc.MAX_SEGMENTS)
    language: str | None = Field(default=None, max_length=12)
    model: str | None = Field(default=None, max_length=60)


class FailIn(BaseModel):
    reason: str = Field(min_length=1, max_length=60)


# ---------------------------------------------------------------- the learner


@router.get("/sources/{source_id}/transcription")
def transcription_view(
    source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return svc.view(db, ctx.user, source_id)


@router.post("/sources/{source_id}/transcription", status_code=201)
def transcribe(
    source_id: uuid.UUID, payload: TranscribeIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    svc.start(db, ctx.user, source_id, payload.language, ctx.request_id)
    db.flush()
    return commit_with_response(db, ctx, payload, 201, svc.view(db, ctx.user, source_id))


@router.post("/transcriptions/{transcription_id}/stop")
def stop(
    transcription_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    key = {"stop": str(transcription_id)}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    t = svc.stop(db, ctx.user, transcription_id, ctx.request_id)
    db.flush()
    return commit_with_response(db, ctx, key, 200, svc.view(db, ctx.user, t.source_id))


# ---------------------------------------------------------------- the server's owner


@router.get("/transcriber/nodes")
def nodes(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return svc.nodes_view(db, ctx.user)


@router.post("/transcriber/nodes", status_code=201)
def add_node(payload: NodeIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    # Not replayed from the idempotency record: the token is shown once and must never be stored.
    node, token = svc.add_node(db, ctx.user, payload.name, ctx.request_id)
    db.commit()
    return JSONResponse(
        {"node": svc.node_view(db, node, node.created_at), "token": token},
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/transcriber/nodes/{node_id}")
def remove_node(node_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    key = {"remove_node": str(node_id)}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    svc.remove_node(db, ctx.user, node_id, ctx.request_id)
    return commit_with_response(db, ctx, key, 200, {"removed": str(node_id)})


# ---------------------------------------------------------------- nodes


def node_ctx(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> TranscriberNode:
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    return svc.node_for_token(db, token)


@router.post("/transcriber/lease")
def lease(payload: LeaseIn, node: TranscriberNode = Depends(node_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    pieces = svc.lease(db, node, batch=payload.batch, model=payload.model, device=payload.device, speed=payload.speed)
    body = {"pieces": [svc.lease_view(db, p) for p in pieces]}
    db.commit()
    return body


@router.get("/transcriber/pieces/{piece_id}/audio")
def piece_audio(
    piece_id: uuid.UUID, node: TranscriberNode = Depends(node_ctx), db: Session = Depends(get_db)
) -> FileResponse:
    path = svc.audio_path(db, node, piece_id)
    return FileResponse(path, media_type="audio/flac", headers={"Cache-Control": "no-store"})


@router.post("/transcriber/heartbeat")
def heartbeat(
    payload: HeartbeatIn, node: TranscriberNode = Depends(node_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    lost = svc.heartbeat(db, node, payload.piece_ids)
    db.commit()
    return {"lost": lost}


@router.post("/transcriber/pieces/{piece_id}/result")
def result(
    piece_id: uuid.UUID, payload: ResultIn, node: TranscriberNode = Depends(node_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    kept = svc.submit(db, node, piece_id, [s.model_dump() for s in payload.segments], payload.language, payload.model)
    db.commit()
    return {"accepted": kept}


@router.post("/transcriber/pieces/{piece_id}/fail")
def fail(
    piece_id: uuid.UUID, payload: FailIn, node: TranscriberNode = Depends(node_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    kept = svc.fail(db, node, piece_id, payload.reason)
    db.commit()
    return {"accepted": kept}
