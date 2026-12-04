from __future__ import annotations

import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..learning.scheduler import local_day_start
from ..models import Concept, Course, ReviewDeferral, ReviewRunItem, ReviewState, StudyTarget
from ..schemas import (
    DeferIn,
    ReviewItemOut,
    ReviewQueueOut,
    ReviewRunAnswerIn,
    ReviewRunStartIn,
    SelfCheckIn,
    WarmUpStartIn,
)
from ..services import grading, review_runs, warm_up
from ..services.events import audit, learning_event
from ..services.ownership import owned
from ..services.review_now import questions_for_review, waiting_answers
from ..services.reviews import recompute, review_queue

router = APIRouter(tags=["reviews"])


def _item(state: ReviewState, concept: Concept, now) -> ReviewItemOut:  # type: ignore[no-untyped-def]
    return ReviewItemOut(
        concept_id=concept.id,
        course_id=concept.course_id,
        term=concept.term,
        due_at=state.due_at,
        is_due=state.due_at <= now,
        step=state.step,
        evidence_count=state.evidence_count,
        lapse_count=state.lapse_count,
        last_review_at=state.last_review_at,
        due_reason=state.due_reason,
        policy_version=state.policy_version,
    )


@router.get("/reviews/due", response_model=ReviewQueueOut)
def due_reviews(
    horizon_days: int = Query(default=0, ge=0, le=60, description="0 = due now; N = due within N local days"),
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> ReviewQueueOut:
    now = clock.now()
    rows = review_queue(db, ctx.user, now, horizon_days)
    return ReviewQueueOut(items=[_item(s, c, now) for s, c in rows], generated_at=now)


@router.get("/reviews/questions")
def review_questions(
    course_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, object]:
    """Review now (2026-11-27): one open question per concept of the course that is due now, to answer from memory
    in the app; concepts without an open question are listed apart."""
    course = owned(db, Course, course_id, ctx.user.id)
    return questions_for_review(db, ctx.user, course, clock.now())


@router.post("/reviews/runs")
def start_review_run(
    payload: ReviewRunStartIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Review now (2026-11-28): continue the course's open review, or start one with the questions due now. The
    questions are fixed for the run; ``run`` is null when nothing can be asked here (none saved, or every due
    concept's answer waits for a grade)."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    course = owned(db, Course, payload.course_id, ctx.user.id)
    try:
        body = review_runs.start(db, ctx.user, course, clock.now(), ctx.request_id)
    except IntegrityError:  # another tab started the same course's run at the same moment: continue that one
        db.rollback()
        body = review_runs.start(db, ctx.user, course, clock.now(), ctx.request_id)
    return commit_with_response(db, ctx, payload, 200, body)


@router.post("/reviews/warm-up")
def start_warm_up(
    payload: WarmUpStartIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """The exam-day warm-up (2026-12-02): up to five short questions on what weighs most on the exam's past papers
    and is almost solid. Only on the day of the exam (409 ``not_exam_day``); ``run`` is null when nothing can be
    asked. Answers go through the review run's answer route."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    target = owned(db, StudyTarget, payload.target_id, ctx.user.id)
    try:
        body = warm_up.start(db, ctx.user, target, clock.now(), ctx.request_id)
    except IntegrityError:  # started at the same moment in another tab: continue that one
        db.rollback()
        target = owned(db, StudyTarget, payload.target_id, ctx.user.id)
        body = warm_up.start(db, ctx.user, target, clock.now(), ctx.request_id)
    return commit_with_response(db, ctx, payload, 200, body)


@router.post("/reviews/runs/{run_id}/items/{position}/self-check")
def warm_up_self_check(
    run_id: uuid.UUID,
    payload: SelfCheckIn,
    position: int = Path(ge=0, le=499),
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """How a warm-up answer went in the learner's own view (got it, partly, missed): saved with the answer, never a
    grade."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    run = review_runs.get_run(db, ctx.user, run_id, for_update=True)
    now = clock.now()
    warm_up.self_check(db, ctx.user, run, position, payload.self_check, now, ctx.request_id)
    return commit_with_response(db, ctx, payload, 200, review_runs.view(db, ctx.user, run, now))


@router.get("/reviews/runs")
def open_review_runs(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, object]:
    """The learner's open reviews (Continue review on the Review page)."""
    return {"items": review_runs.open_runs(db, ctx.user, clock.now())}


@router.get("/reviews/runs/{run_id}")
def get_review_run(
    run_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, object]:
    return review_runs.view(db, ctx.user, review_runs.get_run(db, ctx.user, run_id), clock.now())


@router.post("/reviews/runs/{run_id}/items/{position}/answer")
def answer_review_item(
    run_id: uuid.UUID,
    payload: ReviewRunAnswerIn,
    background: BackgroundTasks,
    position: int = Path(ge=0, le=499),
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Save the answer to one question of the run (persist-first), or change it while it waits for a grade
    (``replace``). A multiple-choice answer is checked at once, without a model."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    run = review_runs.get_run(db, ctx.user, run_id, for_update=True)
    try:
        body = review_runs.answer(db, ctx.user, run, position, payload, clock.now(), ctx.request_id)
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409, "client_request_id_conflict", "This client_request_id was already used for a different answer."
        ) from exc
    item = db.get(ReviewRunItem, (run.id, position))
    if item is not None and item.attempt_id is not None and payload.kind == "answer":
        # Grading in the app, "right away": graded after this response; the run view shows it as it arrives.
        background.add_task(grading.grade_in_turn, ctx.user.id, [item.attempt_id], ctx.request_id, True)
    return commit_with_response(db, ctx, payload, 200, body)


@router.post("/reviews/runs/{run_id}/end")
def end_review_run(
    run_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """End the review; unanswered concepts stay due."""
    if replay := replay_if_seen(db, ctx, None):
        return replay
    run = review_runs.get_run(db, ctx.user, run_id, for_update=True)
    body = review_runs.end(db, ctx.user, run, clock.now(), ctx.request_id)
    audit(
        db,
        actor_id=ctx.user.id,
        action="review_run.end",
        target_type="review_run",
        target_id=run.id,
        details={"answered": body["answered"], "questions": body["total"]},
        request_id=ctx.request_id,
    )
    return commit_with_response(db, ctx, None, 200, body)


@router.get("/answers/waiting")
def answers_waiting(
    course_id: uuid.UUID | None = None, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, object]:
    """Saved answers that still wait for a grade, oldest first (Grade my answers in…, 2026-11-27)."""
    if course_id is not None:
        owned(db, Course, course_id, ctx.user.id)
    return waiting_answers(db, ctx.user, course_id, with_answers=True)


@router.post("/reviews/{concept_id}/defer", response_model=ReviewItemOut)
def defer_review(
    concept_id: uuid.UUID, payload: DeferIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Explicit, audited deferral. Skipping is not deferring: skipped reviews stay due."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    concept = owned(db, Concept, concept_id, ctx.user.id)
    if db.get(ReviewState, (ctx.user.id, concept_id)) is None:
        raise ApiError(409, "not_scheduled", "This concept has no scheduled review yet.")
    now = clock.now()
    until = local_day_start(now, ZoneInfo(ctx.user.timezone), payload.days)
    db.add(
        ReviewDeferral(user_id=ctx.user.id, concept_id=concept_id, deferred_at=now, until=until, reason=payload.reason)
    )
    learning_event(
        db,
        user_id=ctx.user.id,
        entity_type="concept",
        entity_id=concept_id,
        event_type="review.deferred",
        payload={"days": payload.days, "until": until.isoformat()},
        request_id=ctx.request_id,
    )
    audit(
        db,
        actor_id=ctx.user.id,
        action="review.defer",
        target_type="concept",
        target_id=concept_id,
        details={"days": payload.days},
        request_id=ctx.request_id,
    )
    recompute(db, ctx.user, [concept_id], now)
    db.flush()
    state = db.get(ReviewState, (ctx.user.id, concept_id))
    assert state is not None
    return commit_with_response(db, ctx, payload, 200, _item(state, concept, now).model_dump(mode="json"))
