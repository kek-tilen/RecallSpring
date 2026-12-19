"""Read-only overview for the web app: everything RecallSpring stores, owner session only.

Connector tokens never reach these routes (they only authenticate ``/api/v1/connector/*``).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError, not_found
from ..models import Attempt, Concept, Course, Quiz
from ..schemas import ClosedQuestionPatch, ExamStyleIn, PurgeIn, QuizDraftIn, QuizSubmitIn, RetakeIn
from ..services import (
    calendar,
    deleted,
    exam_style,
    grading,
    overview,
    purge,
    results_search,
    server_message,
    week,
)
from ..services import quizzes as quiz_svc
from ..services.ownership import course_alive, owned
from ..services.planner import today_plan
from ..services.quizzes import form_view, results_view

router = APIRouter(tags=["overview"])


def _quiz(db: Session, quiz_id: uuid.UUID, user_id: uuid.UUID, *, lock: bool = False) -> Quiz:
    stmt = select(Quiz).where(Quiz.id == quiz_id, Quiz.user_id == user_id)
    quiz = db.scalar(stmt.with_for_update() if lock else stmt)
    if quiz is None or not course_alive(db, quiz.course_id):
        raise not_found("Simulation")
    return quiz


@router.get("/deleted")
def recently_deleted(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Courses, files, exams, notes, facts, focus blocks and chats deleted in the last 30 days, newest first (restore
    each with its own endpoint)."""
    return deleted.recently_deleted(db, ctx.user)


@router.post("/deleted/purge")
def delete_now(payload: PurgeIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Delete now: removes the chosen Recently deleted items for good (ADR-016 §2). The learner types ``delete``.
    Web session only; no assistant tool reaches it."""
    if payload.confirm.strip().casefold() != "delete":
        raise ApiError(422, "confirm_mismatch", "Type delete to remove these for good.")
    if payload.all == (payload.items is not None):
        raise ApiError(422, "validation_error", "Choose the items to delete, or all of them.")
    items = None if payload.all else [(i.type, i.id) for i in payload.items or []]
    result, files = purge.purge_items(db, db.merge(ctx.user), items, ctx.request_id)
    purge.record_removals(files)
    db.commit()
    purge.remove_files(files)
    return {
        "items": result.items,
        "rows": result.rows,
        "freed_bytes": result.freed_bytes,
        "deleted": deleted.recently_deleted(db, ctx.user),
    }


@router.get("/dashboard")
def dashboard(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {
        "plan": today_plan(db, ctx.user, clock.now(), None, None),
        "message": server_message.for_today(db, ctx.user),
        "attention": overview.attention(db, ctx.user),
        "counts": overview.counts(db, ctx.user),
        "recent": overview.history(db, ctx.user, 12),
    }


class MessageCloseIn(BaseModel):
    id: uuid.UUID


@router.post("/server-message/close", status_code=204)
def close_server_message(payload: MessageCloseIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> None:
    """Today: the learner read the operator's message (services/server_message.py)."""
    server_message.close(db, ctx.user, payload.id)
    db.commit()


@router.get("/overview/week")
def week_review(
    weeks_ago: int = Query(default=0, ge=0, le=52),
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Weekly review: what was recorded in one week (Monday to Sunday) and the exams in the next three weeks."""
    return week.week_review(db, ctx.user, clock.now(), weeks_ago)


@router.get("/overview/courses")
def courses_summary(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return overview.courses_summary(db, ctx.user)


@router.get("/courses/{course_id}/overview")
def course_overview(
    course_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return overview.course_overview(db, ctx.user, owned(db, Course, course_id, ctx.user.id))


@router.get("/concepts/{concept_id}/detail")
def concept_detail(
    concept_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return overview.concept_detail(db, ctx.user, owned(db, Concept, concept_id, ctx.user.id))


@router.get("/quizzes")
def list_quizzes(
    course_id: uuid.UUID | None = None, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    stmt = (
        select(Quiz)
        .join(Course, Course.id == Quiz.course_id)
        .where(Quiz.user_id == ctx.user.id, Course.deleted_at.is_(None))
        .order_by(Quiz.created_at.desc())
    )
    if course_id is not None:
        stmt = stmt.where(Quiz.course_id == course_id)
    return [overview.quiz_summary(db, q) for q in db.scalars(stmt)]


@router.get("/quizzes/{quiz_id}")
def get_quiz(quiz_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Open simulations show questions only (no answer keys); submitted ones show answers, grades and keys."""
    quiz = _quiz(db, quiz_id, ctx.user.id)
    view = form_view(db, quiz) if quiz.status == "open" else results_view(db, quiz)
    return {
        "course_id": str(quiz.course_id),
        "created_at": quiz.created_at.isoformat(),
        **view,
        "comparison": quiz_svc.comparison(db, quiz),
    }


@router.get("/attempts")
def list_attempts(
    course_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    if course_id is not None:
        owned(db, Course, course_id, ctx.user.id)
    return overview.attempts_list(db, ctx.user, course_id, limit)


@router.get("/results/simulations")
def search_simulations(
    course_id: uuid.UUID | None = None,
    q: str | None = Query(default=None, max_length=results_search.MAX_QUERY),
    kind: str | None = Query(default=None, pattern="^(practice|diagnostic)$"),
    score: str | None = Query(default=None, pattern="^(low|mid|high)$"),
    when: str | None = Query(default=None, pattern="^(7d|30d)$"),
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=10, ge=1, le=100),
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Results › Simulations (2026-11-30): search (titles and questions, case and accents ignored) and filters,
    a page of simulation families at a time, newest change first."""
    if course_id is not None:
        owned(db, Course, course_id, ctx.user.id)
    return results_search.simulations(
        db,
        ctx.user,
        clock.now(),
        course_id=course_id,
        q=q,
        kind=kind,
        score=score,
        when=when,
        offset=offset,
        limit=limit,
    )


@router.get("/results/answers")
def search_answers(
    course_id: uuid.UUID | None = None,
    q: str | None = Query(default=None, max_length=results_search.MAX_QUERY),
    grade: str | None = Query(default=None, pattern="^(waiting|low|[0-4])$"),
    when: str | None = Query(default=None, pattern="^(7d|30d)$"),
    offset: int = Query(default=0, ge=0, le=100_000),
    limit: int = Query(default=20, ge=1, le=100),
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Results › Answers (2026-11-30): search (question and answer) and filters, a page at a time, so every
    answer can be found, not only the latest ones."""
    if course_id is not None:
        owned(db, Course, course_id, ctx.user.id)
    return results_search.answers(
        db, ctx.user, clock.now(), course_id=course_id, q=q, grade=grade, when=when, offset=offset, limit=limit
    )


@router.get("/history")
def history(
    limit: int = Query(default=100, ge=1, le=500), ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    return overview.history(db, ctx.user, limit)


# ---------------------------------------------------------------- answering a simulation in the web app


@router.post("/quizzes/{quiz_id}/open")
def open_quiz(quiz_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    """The same form Claude opens: questions without answer keys; starts the clock on first open."""
    quiz = _quiz(db, quiz_id, ctx.user.id, lock=True)
    quiz_svc.mark_opened(quiz)
    db.flush()
    body = {"course_id": str(quiz.course_id), "created_at": quiz.created_at.isoformat(), **form_view(db, quiz)}
    db.commit()
    return JSONResponse(body)


@router.post("/quizzes/{quiz_id}/draft")
def save_quiz_draft(
    quiz_id: uuid.UUID, payload: QuizDraftIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    quiz = _quiz(db, quiz_id, ctx.user.id, lock=True)
    quiz_svc.save_draft(quiz, payload.answers, payload.base_revision)
    db.commit()
    return JSONResponse(
        {"saved_at": quiz.draft_saved_at.isoformat() if quiz.draft_saved_at else None, "revision": quiz.draft_revision}
    )


@router.post("/quizzes/{quiz_id}/submit")
def submit_quiz(
    quiz_id: uuid.UUID,
    payload: QuizSubmitIn,
    background: BackgroundTasks,
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Saves every answer exactly (captured in the web app), grades multiple-choice items from the key.
    Open answers wait for the assistant, or are graded in the app with the learner's own key."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    quiz = _quiz(db, quiz_id, ctx.user.id, lock=True)
    quiz_svc.submit(
        db, ctx.user, quiz, payload.client_request_id, payload.answers, ctx.request_id, captured_via="app_ui"
    )
    db.flush()
    body = {"course_id": str(quiz.course_id), "created_at": quiz.created_at.isoformat(), **results_view(db, quiz)}
    waiting = list(
        db.scalars(
            select(Attempt.id)
            .where(Attempt.quiz_id == quiz.id, Attempt.status == "saved_awaiting_evaluation")
            .order_by(Attempt.submitted_at, Attempt.id)
        )
    )
    if waiting:  # grading in the app, "right away": one after another, after this response
        background.add_task(grading.grade_in_turn, ctx.user.id, waiting, ctx.request_id, True)
    return commit_with_response(db, ctx, payload, 200, body)


@router.post("/quizzes/{quiz_id}/retake", status_code=201)
def retake_quiz(
    quiz_id: uuid.UUID, payload: RetakeIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """A new version of a submitted simulation with the same questions (all, or those without full points); the
    earlier versions stay as they were (2026-11-26)."""
    key = {"retake": str(quiz_id), **payload.model_dump()}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    source = _quiz(db, quiz_id, ctx.user.id, lock=True)
    quiz = quiz_svc.retake(db, ctx.user, source, payload.scope, "web", ctx.request_id)
    return commit_with_response(db, ctx, key, 201, {"quiz_id": str(quiz.id), "version": quiz.version})


@router.put("/quizzes/{quiz_id}/questions/{question_id}")
def edit_closed_question(
    quiz_id: uuid.UUID,
    question_id: uuid.UUID,
    payload: ClosedQuestionPatch,
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Edit a closed question of a simulation (F2): text, options, correct ones, count display, points here.
    Answers already given keep their grades."""
    key = {"edit": str(question_id), "quiz": str(quiz_id), **payload.model_dump(mode="json")}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    quiz = _quiz(db, quiz_id, ctx.user.id, lock=True)
    quiz_svc.edit_closed(db, ctx.user, quiz, question_id, payload, ctx.request_id)
    view = form_view(db, quiz) if quiz.status == "open" else results_view(db, quiz)
    body = {"course_id": str(quiz.course_id), "created_at": quiz.created_at.isoformat(), **view}
    return commit_with_response(db, ctx, key, 200, body)


# ---------------------------------------------------------------- exam style (F2, 2026-12-05)


def _live_course(db: Session, course_id: uuid.UUID, user_id: uuid.UUID) -> Course:
    course = owned(db, Course, course_id, user_id)
    if course.deleted_at is not None:
        raise not_found("Course")
    return course


@router.get("/courses/{course_id}/exam-style")
def get_exam_style(course_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> Any:
    """The course's rule and count display for questions with several correct options, and an assistant's
    suggestion from an old paper when one is waiting."""
    return exam_style.view(_live_course(db, course_id, ctx.user.id))


@router.put("/courses/{course_id}/exam-style")
def set_exam_style(
    course_id: uuid.UUID, payload: ExamStyleIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    key = {"exam_style": str(course_id), **payload.model_dump()}
    if replay := replay_if_seen(db, ctx, key):
        return replay
    course = _live_course(db, course_id, ctx.user.id)
    exam_style.set_style(db, ctx.user, course, payload.rule, payload.count_display, "web", ctx.request_id)
    db.flush()
    return commit_with_response(db, ctx, key, 200, exam_style.view(course))


@router.post("/courses/{course_id}/exam-style/dismiss")
def dismiss_exam_style(
    course_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Set an assistant's suggestion aside; the course keeps its current style."""
    course = _live_course(db, course_id, ctx.user.id)
    exam_style.dismiss(db, ctx.user, course, ctx.request_id)
    db.commit()
    return JSONResponse(exam_style.view(course))


# ---------------------------------------------------------------- calendar export


@router.get("/calendar.ics")
def calendar_export(
    group_id: uuid.UUID | None = None, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> Response:
    """All upcoming exams and kolokviji as an iCalendar file (all-day events with a reminder the day before)."""
    body = calendar.exams_ics(db, ctx.user, group_id)
    return Response(
        body,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="recallspring-exams.ics"',
            "Cache-Control": "private, no-store",
        },
    )
