from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..models import Assessment, Attempt, Question, StudySession
from ..schemas import AttemptCreatedOut, AttemptIn, AttemptOut, ChallengeIn, SelfAssessmentIn
from ..services import attempts as svc
from ..services import grading
from ..services import photos as photo_svc
from ..services import self_assessment as self_svc
from ..services.ownership import owned
from ..services.reviews import concept_ids_for_question, recompute

router = APIRouter(tags=["attempts"])


def _created_body(attempt: Attempt) -> dict[str, Any]:
    return AttemptCreatedOut(attempt_id=attempt.id, status=attempt.status, saved_at=attempt.submitted_at).model_dump(
        mode="json"
    )


def _existing_for_client_request(db: Session, ctx: WriteCtx, payload: AttemptIn) -> JSONResponse:
    """Same client_request_id seen before (e.g. an outbox replay with a new key): never store a duplicate."""
    existing = svc.find_by_client_request(db, ctx.user.id, payload.client_request_id)
    assert existing is not None
    if existing.question_id != payload.question_id or existing.answer_text != payload.answer_text:
        raise ApiError(
            409, "client_request_id_conflict", "This client_request_id was already used for a different answer."
        )
    return JSONResponse(_created_body(existing), status_code=200, headers={"Idempotent-Replay": "true"})


@router.post("/attempts", status_code=201, response_model=AttemptCreatedOut)
def create_attempt(
    payload: AttemptIn,
    background: BackgroundTasks,
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Durably save the learner's exact answer. The 201 is sent only after the database commit (FR-09). With
    grading in the app set to "right away", the answer is graded after the response (services/grading.py)."""
    response = save_attempt(db, ctx, payload, captured_via="app_ui")
    if response.status_code == 201 and payload.kind == "answer":
        attempt_id = uuid.UUID(json.loads(bytes(response.body))["attempt_id"])
        background.add_task(grading.grade_in_turn, ctx.user.id, [attempt_id], ctx.request_id, True)
    return response


def save_attempt(db: Session, ctx: WriteCtx, payload: AttemptIn, *, captured_via: str) -> JSONResponse:
    """Shared by the web app (``app_ui``) and the Claude connector (``answer_form``/``assistant_transcription``)."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    if svc.find_by_client_request(db, ctx.user.id, payload.client_request_id) is not None:
        return _existing_for_client_request(db, ctx, payload)
    question = owned(db, Question, payload.question_id, ctx.user.id)
    if payload.session_id is not None:
        owned(db, StudySession, payload.session_id, ctx.user.id)
    if len(payload.answer_text) > get_settings().max_answer_chars:
        raise ApiError(422, "answer_too_long", "The answer is too long to save.")
    photo_ids = photo_svc.checked(db, ctx.user.id, payload.photo_ids, question.course_id)
    try:
        attempt = svc.create_attempt(
            db,
            user=ctx.user,
            question=question,
            session_id=payload.session_id,
            client_request_id=payload.client_request_id,
            kind=payload.kind,
            answer_text=payload.answer_text,
            answer_mode=payload.answer_mode,
            captured_via=captured_via,
            request_id=ctx.request_id,
            photo_ids=photo_ids,
            # Only RecallSpring's answer forms measure time; an assistant's transcription of a chat answer has none.
            answer_seconds=None if captured_via == "assistant_transcription" else payload.answer_seconds,
            unsure=payload.unsure,
        )
    except IntegrityError:
        db.rollback()
        return _existing_for_client_request(db, ctx, payload)
    return commit_with_response(db, ctx, payload, 201, _created_body(attempt))


@router.get("/attempts/{attempt_id}", response_model=AttemptOut)
def get_attempt(
    attempt_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return svc.attempt_view(db, owned(db, Attempt, attempt_id, ctx.user.id))


@router.post("/attempts/{attempt_id}/evaluate", response_model=AttemptOut)
async def evaluate_attempt(attempt_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx)) -> JSONResponse:
    """User-initiated evaluation: with the learner's own key when set up (services/grading.py), otherwise the
    server's development provider. Safe to retry; never duplicates grades."""
    return await grading.evaluate(ctx.user.id, attempt_id, ctx.request_id, ctx)


@router.get("/attempts/{attempt_id}/self-assessment")
def self_assessment_view(
    attempt_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The expected points (and cited pages) to check a saved answer against, and whether a self-assessment is
    possible (no grade yet, the question has expected points)."""
    return self_svc.check_view(db, ctx.user, owned(db, Attempt, attempt_id, ctx.user.id))


@router.post("/attempts/{attempt_id}/self-assessment")
def record_self_assessment(
    attempt_id: uuid.UUID, payload: SelfAssessmentIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Append the learner's own provisional grade (audited); an assistant checks it later. Returns the attempt and
    the review schedule it produced (a short follow-up, never a longer interval)."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    attempt = owned(db, Attempt, attempt_id, ctx.user.id, for_update=True)
    self_svc.record(db, ctx.user, attempt, list(payload.points), payload.grade, payload.reason, ctx.request_id)
    schedules = recompute(db, ctx.user, concept_ids_for_question(db, attempt.question_id), clock.now())
    body = {
        **svc.attempt_view(db, attempt),
        "schedule": [
            {"concept_id": str(cid), "due_at": s.due_at.isoformat(), "reason": s.reason.message}
            for cid, s in schedules.items()
            if s is not None
        ],
    }
    return commit_with_response(db, ctx, payload, 200, body)


@router.post("/assessments/{assessment_id}/challenge", response_model=AttemptOut)
def challenge_assessment(
    assessment_id: uuid.UUID, payload: ChallengeIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Record disagreement; with ``corrected_grade`` it appends a human assessment and recomputes the schedule."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    original = db.get(Assessment, assessment_id)
    if original is None or original.user_id != ctx.user.id:
        raise ApiError(404, "not_found", "Assessment not found.")
    attempt = owned(db, Attempt, original.attempt_id, ctx.user.id, for_update=True)
    svc.record_correction(
        db,
        user=ctx.user,
        attempt=attempt,
        original=original,
        reason=payload.reason,
        corrected_grade=payload.corrected_grade,
        request_id=ctx.request_id,
    )
    return commit_with_response(db, ctx, payload, 200, svc.attempt_view(db, attempt))
