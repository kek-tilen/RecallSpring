"""Review now runs (migration 0045, 2026-11-28): the review is kept, so the learner can leave and continue.

* ``start``: the open run of the course, or a new one with the questions of ``questions_for_review`` (fixed from
  then on). At most one open run per course.
* ``answer``: saves the answer to one question of the run (persist-first, the same attempt as anywhere else), with
  an optional note for the assistant. A multiple-choice question is checked at once without a model: a correct
  answer counts as Partial (2), so recognition alone never pushes the next review weeks away; a guess never counts
  as known. ``replace`` is Change answer: allowed while an open answer still waits for a grade (nothing graded it,
  not even the learner); the earlier attempt keeps its text, gets status ``replaced`` and is never graded.
* ``end``: the learner ends the run; unanswered concepts simply stay due. A run also ends once every question has
  an answer (``finished``) and is not continued 3 days after it was last used (``expired``).

Nothing here calls a model, and nothing changes a review date except the grades themselves (``recompute``).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError, not_found
from ..models import Assessment, Attempt, Concept, Course, Question, ReviewRun, ReviewRunItem, StudyTarget, User
from . import exam_style, photos
from .attempts import add_assessment, create_attempt, find_by_client_request
from .events import audit, learning_event
from .review_now import questions_for_review
from .reviews import concept_ids_for_question, effective_assessment, recompute
from .warm_up import key_points, paper_counts

EXPIRE_AFTER = timedelta(days=3)
MCQ_REVIEW_RUBRIC = "deterministic-mcq-review-v1"
NOTE_MAX = 1000


def is_open(run: ReviewRun, now: datetime) -> bool:
    return run.ended_at is None and run.last_active_at > now - EXPIRE_AFTER


def get_run(db: Session, user: User, run_id: uuid.UUID, *, for_update: bool = False) -> ReviewRun:
    stmt = select(ReviewRun).where(ReviewRun.id == run_id, ReviewRun.user_id == user.id)
    if for_update:
        stmt = stmt.with_for_update()
    run = db.scalar(stmt)
    course = db.get(Course, run.course_id) if run is not None else None
    if run is None or course is None or course.deleted_at is not None:
        raise not_found("Review")
    return run


def _expire(db: Session, run: ReviewRun, now: datetime, request_id: str | None) -> None:
    run.ended_at = now
    run.end_reason = "expired"
    learning_event(
        db,
        user_id=run.user_id,
        entity_type="review_run",
        entity_id=run.id,
        event_type="review_run.expired",
        payload={},
        request_id=request_id,
    )


def start(db: Session, user: User, course: Course, now: datetime, request_id: str) -> dict[str, Any]:
    """The open run of the course (continued), or a new one. ``run`` is None when nothing can be asked here."""
    run = db.scalar(
        select(ReviewRun)
        .where(
            ReviewRun.user_id == user.id,
            ReviewRun.course_id == course.id,
            ReviewRun.kind == "review",
            ReviewRun.ended_at.is_(None),
        )
        .with_for_update()
    )
    if run is not None and not is_open(run, now):
        _expire(db, run, now, request_id)
        db.flush()
        run = None
    if run is not None:
        run.last_active_at = now
        return {"run": view(db, user, run, now), "started": False}
    plan = questions_for_review(db, user, course, now)
    if not plan["items"]:
        return {
            "run": None,
            "started": False,
            "without_question": plan["without_question"],
            "waiting": plan["waiting"],
        }
    run = ReviewRun(
        user_id=user.id,
        course_id=course.id,
        without_question=plan["without_question"],
        started_at=now,
        last_active_at=now,
    )
    db.add(run)
    db.flush()
    for position, item in enumerate(plan["items"][:500]):
        db.add(
            ReviewRunItem(
                run_id=run.id,
                position=position,
                concept_id=uuid.UUID(item["concept_id"]),
                question_id=uuid.UUID(item["question_id"]),
            )
        )
    learning_event(
        db,
        user_id=user.id,
        entity_type="review_run",
        entity_id=run.id,
        event_type="review_run.started",
        payload={"course_id": str(course.id), "questions": len(plan["items"]), "waiting": len(plan["waiting"])},
        request_id=request_id,
    )
    db.flush()
    return {"run": view(db, user, run, now), "started": True}


def can_change(attempt: Attempt, question: Question, assessed: bool) -> bool:
    return (
        attempt.kind == "answer"
        and question.question_type == "open"
        and attempt.status == "saved_awaiting_evaluation"
        and not assessed
    )


def answer(
    db: Session, user: User, run: ReviewRun, position: int, payload: Any, now: datetime, request_id: str
) -> dict[str, Any]:
    if run.end_reason == "expired" or (run.ended_at is None and not is_open(run, now)):
        raise ApiError(409, "review_expired", "This review was not continued for 3 days. Start a new one.")
    item = db.get(ReviewRunItem, (run.id, position))
    if item is None:
        raise not_found("Question")
    question = db.get(Question, item.question_id)
    assert question is not None
    existing = find_by_client_request(db, user.id, payload.client_request_id)
    if existing is not None:
        if existing.id != item.attempt_id:
            raise ApiError(
                409, "client_request_id_conflict", "This client_request_id was already used for a different answer."
            )
        return view(db, user, run, now)
    old = db.get(Attempt, item.attempt_id) if item.attempt_id else None
    if run.ended_at is not None and not payload.replace:
        raise ApiError(409, "review_ended", "This review has ended. Start a new one for what is still due.")
    if old is not None and not payload.replace:
        raise ApiError(409, "already_answered", "This question already has an answer in this review.")
    if payload.replace:
        if old is None:
            raise ApiError(409, "nothing_to_change", "This question has no answer to change yet.")
        assessed = db.scalar(select(Assessment.id).where(Assessment.attempt_id == old.id).limit(1)) is not None
        if not can_change(old, question, assessed):
            raise ApiError(
                409, "answer_locked", "This answer can no longer be changed: it is being graded or already has a grade."
            )
    note = (payload.learner_note or "").strip() or None
    if note is not None and len(note) > NOTE_MAX:
        raise ApiError(422, "note_too_long", f"The note for your assistant can be at most {NOTE_MAX} characters.")
    mcq = question.question_type == "mcq"
    multi = question.question_type == "multi"
    keys = {o["key"]: o["text"] for o in (question.options or [])} if mcq or multi else {}
    option = payload.option if mcq and payload.kind == "answer" else None
    if mcq and payload.kind == "answer" and option not in keys:
        raise ApiError(422, "invalid_option", "Choose one of the options, or I don't know.")
    ticked = sorted(set(payload.options or [])) if multi and payload.kind == "answer" else []
    if multi and payload.kind == "answer" and (not ticked or any(k not in keys for k in ticked)):
        raise ApiError(422, "invalid_option", "Tick at least one of the options, or I don't know.")
    if mcq or multi:
        text = f"{option}) {keys[option]}" if option is not None else "; ".join(f"{k}) {keys[k]}" for k in ticked)
        photo_ids: list[uuid.UUID] = []
    else:
        text = payload.answer_text if payload.kind == "answer" else ""
        photo_ids = (
            photos.checked(db, user.id, payload.photo_ids, question.course_id) if payload.kind == "answer" else []
        )
    attempt = create_attempt(
        db,
        user=user,
        question=question,
        session_id=None,
        client_request_id=payload.client_request_id,
        kind=payload.kind,
        answer_text=text,
        answer_mode=payload.answer_mode,
        captured_via="app_ui",
        request_id=request_id,
        photo_ids=photo_ids,
        answer_seconds=payload.answer_seconds,
        unsure=payload.unsure and not (mcq or multi),
    )
    attempt.learner_note = note
    if option is not None:
        _check_choice(db, user, attempt, question, option, keys, bool(payload.guessing), now)
    if ticked:
        from .quizzes import grade_multi

        grade_multi(
            db, user, attempt, question, db.get(Course, question.course_id), ticked, bool(payload.guessing), review=True
        )
        recompute(db, user, concept_ids_for_question(db, question.id), now)
    if old is not None:
        old.status = "replaced"
        old.replaced_by_id = attempt.id
        audit(
            db,
            actor_id=user.id,
            action="attempt.replaced",
            target_type="attempt",
            target_id=old.id,
            details={"by": str(attempt.id), "review_run_id": str(run.id)},
            request_id=request_id,
        )
    item.attempt_id = attempt.id
    run.last_active_at = now
    db.flush()
    if run.ended_at is None and all(
        i.attempt_id is not None for i in db.scalars(select(ReviewRunItem).where(ReviewRunItem.run_id == run.id))
    ):
        run.ended_at = now
        run.end_reason = "finished"
        learning_event(
            db,
            user_id=user.id,
            entity_type="review_run",
            entity_id=run.id,
            event_type="review_run.finished",
            payload={},
            request_id=request_id,
        )
    db.flush()
    return view(db, user, run, now)


def _check_choice(
    db: Session,
    user: User,
    attempt: Attempt,
    question: Question,
    option: str,
    keys: dict[str, str],
    guessing: bool,
    now: datetime,
) -> None:
    correct = (question.rubric or {}).get("correct_option")
    right = option == correct
    attempt.selected_option = option
    attempt.guessing = guessing
    shown = f"{correct}) {keys[correct]}" if correct in keys else "not saved with this question"
    add_assessment(
        db,
        user_id=user.id,
        attempt=attempt,
        data={
            "rubric_version": MCQ_REVIEW_RUBRIC,
            "status": "final",
            # Recognition is easier than recall: a correct choice counts as Partial in a review (2026-11-28).
            "grade": 2 if right else 0,
            "confidence": "low" if guessing else "medium",
            "feedback": (f"Correct: {option}) {keys[option]}." if right else f"The correct answer is {shown}.")
            + (" You marked it as a guess, so it does not count as known." if guessing else ""),
        },
        evaluator_kind="deterministic",
        provider=None,
        model=None,
        model_reported_by=None,
        simulated=False,
        flags=[],
    )
    attempt.status = "evaluated"
    db.flush()
    recompute(db, user, concept_ids_for_question(db, question.id), now)


def end(db: Session, user: User, run: ReviewRun, now: datetime, request_id: str) -> dict[str, Any]:
    if run.ended_at is None:
        run.ended_at = now
        run.end_reason = "ended"
        answered = db.scalars(select(ReviewRunItem.attempt_id).where(ReviewRunItem.run_id == run.id)).all()
        learning_event(
            db,
            user_id=user.id,
            entity_type="review_run",
            entity_id=run.id,
            event_type="review_run.ended",
            payload={"answered": sum(1 for a in answered if a is not None), "questions": len(answered)},
            request_id=request_id,
        )
        db.flush()
    return view(db, user, run, now)


def view(db: Session, user: User, run: ReviewRun, now: datetime) -> dict[str, Any]:
    rows = db.execute(
        select(ReviewRunItem, Question, Concept)
        .join(Question, Question.id == ReviewRunItem.question_id)
        .join(Concept, Concept.id == ReviewRunItem.concept_id)
        .where(ReviewRunItem.run_id == run.id)
        .order_by(ReviewRunItem.position)
    ).all()
    attempt_ids = [item.attempt_id for item, _, _ in rows if item.attempt_id is not None]
    attempts = {a.id: a for a in db.scalars(select(Attempt).where(Attempt.id.in_(attempt_ids)))} if attempt_ids else {}
    assessments: dict[uuid.UUID, list[Assessment]] = defaultdict(list)
    if attempt_ids:
        for a in db.scalars(
            select(Assessment).where(Assessment.attempt_id.in_(attempt_ids)).order_by(Assessment.created_at)
        ):
            assessments[a.attempt_id].append(a)
    items = []
    course_of = {run.course_id: db.get(Course, run.course_id)}
    warm = run.kind == "warm_up"
    papers = paper_counts(db, run.target_id) if warm and run.target_id else {}
    for item, question, concept in rows:
        attempt = attempts.get(item.attempt_id) if item.attempt_id else None
        extra: dict[str, Any] = {}
        if warm:
            # The key points only once the question is answered (2026-12-02), then the learner's self-check.
            on = papers.get(str(item.concept_id))
            extra = {
                "self_check": item.self_check,
                "papers": {"on": on[0], "of": on[1]} if on else None,
                "key_points": [],
                "sources": [],
            }
            if attempt is not None:
                extra.update(key_points(db, question))
        items.append(
            {
                **extra,
                "position": item.position,
                "concept_id": str(concept.id),
                "term": concept.term,
                "question_id": str(question.id),
                "question_type": question.question_type,
                "bloom_level": question.bloom_level,
                "prompt": question.prompt,
                "options": [{"key": o["key"], "text": o["text"]} for o in (question.options or [])]
                if question.question_type in ("mcq", "multi")
                else None,
                # F2: in a review there are no points; the number of correct options shows only when "shown".
                "select": len((question.rubric or {}).get("correct_options", []))
                if question.question_type == "multi"
                and exam_style.count_display(course_of.get(question.course_id), question) == "shown"
                else None,
                "answer": _answer_view(db, attempt, question, assessments.get(attempt.id, []))
                if attempt is not None
                else None,
            }
        )
    course = db.get(Course, run.course_id)
    target = db.get(StudyTarget, run.target_id) if run.target_id else None
    open_now = is_open(run, now)
    unanswered = [i["position"] for i in items if i["answer"] is None]
    return {
        "id": str(run.id),
        "course_id": str(run.course_id),
        "course_title": course.title if course else "",
        "kind": run.kind,
        "target_id": str(run.target_id) if run.target_id else None,
        "target_name": target.name if target else None,
        "started_at": run.started_at.isoformat(),
        "last_active_at": run.last_active_at.isoformat(),
        "expires_at": (run.last_active_at + EXPIRE_AFTER).isoformat() if open_now else None,
        "ended_at": run.ended_at.isoformat() if run.ended_at else None,
        "end_reason": run.end_reason or (None if open_now else "expired"),
        "open": open_now,
        "total": len(items),
        "answered": len(items) - len(unanswered),
        "next_position": unanswered[0] if unanswered else None,
        "items": items,
        "without_question": run.without_question,
    }


def _answer_view(db: Session, attempt: Attempt, question: Question, assessments: list[Assessment]) -> dict[str, Any]:
    eff = effective_assessment(assessments)
    mcq = question.question_type in ("mcq", "multi")
    return {
        "attempt_id": str(attempt.id),
        "kind": attempt.kind,
        "answer_text": attempt.answer_text,
        "selected_option": attempt.selected_option,
        "correct_option": (question.rubric or {}).get("correct_option") if mcq else None,
        "selected_options": attempt.selected_options,
        "correct_options": (question.rubric or {}).get("correct_options") if mcq else None,
        "scoring": eff.rubric_scores if eff and question.question_type == "multi" else None,
        "unsure": attempt.guessing and not mcq,
        "guessing": attempt.guessing and mcq,
        "learner_note": attempt.learner_note,
        "status": attempt.status,
        "submitted_at": attempt.submitted_at.isoformat(),
        "photos": photos.views(db, attempt.photo_ids),
        "grade": eff.grade if eff else None,
        "grade_status": eff.status if eff else None,
        "evaluator_kind": eff.evaluator_kind if eff else None,
        "provider": eff.provider if eff else None,
        "model": eff.model if eff else None,
        "evidence": list(eff.evidence_refs or []) if eff else [],
        "evaluation_error": attempt.last_evaluation_error if attempt.status == "saved_awaiting_evaluation" else None,
        "feedback": eff.feedback if eff else None,
        "can_change": can_change(attempt, question, bool(assessments)),
    }


def open_runs(db: Session, user: User, now: datetime) -> list[dict[str, Any]]:
    """The learner's open runs (for the Review page): how far each got and where it continues."""
    runs = db.scalars(
        select(ReviewRun)
        .join(Course, Course.id == ReviewRun.course_id)
        .where(
            ReviewRun.user_id == user.id,
            ReviewRun.kind == "review",
            ReviewRun.ended_at.is_(None),
            ReviewRun.last_active_at > now - EXPIRE_AFTER,
            Course.deleted_at.is_(None),
        )
        .order_by(ReviewRun.last_active_at.desc())
    ).all()
    out = []
    for run in runs:
        rows = db.execute(
            select(ReviewRunItem.position, Attempt.kind)
            .outerjoin(Attempt, Attempt.id == ReviewRunItem.attempt_id)
            .where(ReviewRunItem.run_id == run.id)
            .order_by(ReviewRunItem.position)
        ).all()
        states = [kind for _, kind in rows]
        unanswered = [pos for pos, kind in rows if kind is None]
        out.append(
            {
                "id": str(run.id),
                "course_id": str(run.course_id),
                "started_at": run.started_at.isoformat(),
                "last_active_at": run.last_active_at.isoformat(),
                "total": len(rows),
                "answered": len(rows) - len(unanswered),
                "next_position": unanswered[0] if unanswered else None,
                "states": states,
            }
        )
    return out
