"""Facts (ADR-015, 2026-11-29): the course's Facts tab, a round on Review, answers and the new-a-day pace."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..models import Course, FactAnswer
from ..schemas import FactAnswerIn, FactDecisionIn, FactPatch, FactsIn, FactsPaceIn
from ..services import facts as svc
from ..services.ownership import owned

router = APIRouter(tags=["facts"])

LEARNER = {"origin": "learner", "model": None, "model_reported_by": None}


@router.get("/courses/{course_id}/facts")
def list_facts(course_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The course's facts with their state (new, learning, due, recalled), and the pace for the next exam."""
    course = owned(db, Course, course_id, ctx.user.id)
    return svc.course_facts(db, ctx.user, course, clock.now())


@router.post("/courses/{course_id}/facts", status_code=201)
def add_facts(
    course_id: uuid.UUID, payload: FactsIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """The learner's own facts. A question the course already has is skipped (``skipped``)."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    course = owned(db, Course, course_id, ctx.user.id)
    body = svc.create(db, ctx.user, course, [f.model_dump() for f in payload.facts], LEARNER, ctx.request_id)
    return commit_with_response(db, ctx, payload, 201, body)


@router.patch("/facts/{fact_id}")
def update_fact(
    fact_id: uuid.UUID, payload: FactPatch, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Fix a fact's question, answer, other accepted answers or group. Its schedule stays (audited)."""
    fact = svc.owned_fact(db, ctx.user.id, fact_id)
    body = svc.update(db, ctx.user, fact, payload.model_dump(exclude_unset=True), ctx.request_id)
    db.commit()
    return body


@router.delete("/facts/{fact_id}")
def remove_fact(fact_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Remove a fact after the learner confirmed it; restorable for 30 days (soft delete, audited)."""
    fact = svc.owned_fact(db, ctx.user.id, fact_id)
    body = svc.remove(db, ctx.user, fact, clock.now(), ctx.request_id)
    db.commit()
    return body


@router.post("/facts/{fact_id}/restore")
def restore_fact(fact_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    fact = svc.owned_fact(db, ctx.user.id, fact_id, deleted=True)
    body = svc.restore(db, ctx.user, fact, clock.now(), ctx.request_id)
    db.commit()
    return body


@router.get("/facts/due")
def facts_due(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Per course: facts due today, new ones for today and about how long it takes (Review)."""
    return svc.due_overview(db, ctx.user, clock.now())


@router.get("/courses/{course_id}/facts/round")
def facts_round(course_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The facts to go through now (at most 30): due ones first, then today's new ones, shown with their answer."""
    course = owned(db, Course, course_id, ctx.user.id)
    return svc.round_for(db, ctx.user, course, clock.now())


@router.post("/facts/{fact_id}/answers", status_code=201)
def answer_fact(
    fact_id: uuid.UUID, payload: FactAnswerIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Save the answer as written, then check it without a model. Sending the same ``client_request_id`` again
    returns the first outcome."""
    fact = svc.owned_fact(db, ctx.user.id, fact_id)
    kwargs = {
        "client_request_id": payload.client_request_id,
        "mode": payload.mode,
        "text": payload.text,
        "seconds": payload.answer_seconds,
    }
    try:
        body = svc.answer(db, ctx.user, fact, now=clock.now(), **kwargs)
        db.commit()
    except IntegrityError:
        db.rollback()  # the same answer sent twice at once: the first one stands
        seen = db.scalar(
            select(FactAnswer).where(
                FactAnswer.user_id == ctx.user.id, FactAnswer.client_request_id == payload.client_request_id
            )
        )
        if seen is None:
            raise
        fact = svc.owned_fact(db, ctx.user.id, seen.fact_id)
        body = svc.answer(db, ctx.user, fact, now=clock.now(), **kwargs)
    return body


@router.post("/facts/answers/{answer_id}/decision")
def decide_fact_answer(
    answer_id: uuid.UUID, payload: FactDecisionIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The learner's call on a close answer (Count as right / Not this time) or a shown one (Knew it / Didn't know)."""
    body = svc.decide(db, ctx.user, answer_id, payload.decision, clock.now())
    db.commit()
    return body


@router.post("/courses/{course_id}/facts/pace")
def set_facts_pace(
    course_id: uuid.UUID, payload: FactsPaceIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """New facts a day, and more until an exam when the learner accepts the suggestion (audited)."""
    course = owned(db, Course, course_id, ctx.user.id)
    if payload.no_limit and payload.per_day is not None:
        raise ApiError(422, "facts_pace_conflict", "Choose a number a day or no limit, not both.")
    svc.set_pace(
        db,
        ctx.user,
        course,
        payload.per_day,
        payload.boost_per_day,
        payload.boost_until,
        clock.now(),
        no_limit=payload.no_limit,
        set_boost=bool({"boost_per_day", "boost_until"} & payload.model_fields_set),
    )
    db.commit()
    return svc.summary(db, ctx.user, course, clock.now())
