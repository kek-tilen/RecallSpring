"""Exam-day warm-up (2026-12-02): on the day of an exam, a few short questions on what weighs most on that exam's
past papers and what the learner almost has. Nothing new, no relearning loop, no harder offer.

* ``pick``: up to five studied concepts of the exam's scope, ordered by their weight on the confirmed past papers,
  then by how close they are to solid (last grade Partial, then Solid, then at most one Fragile and only when it
  weighs more; Transfer, No evidence and not studied never), each with one Bloom 1-2 question (open first), the one
  answered longest ago, never one answered today.
* ``start``: a review run of kind ``warm_up`` for the exam (continued when one is open). Answers go through the
  usual review-run answer (persist-first, graded later the usual way).
* ``self_check``: the learner's own view after the key points (got it, partly, missed): never a grade.

Nothing here calls a model or changes a review date; a warm-up answer is an ordinary attempt, and the exam layer
already keeps every review of the exam's concepts off the exam day.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..models import (
    Attempt,
    Concept,
    Question,
    QuestionConcept,
    ReviewRun,
    ReviewRunItem,
    ReviewState,
    Source,
    SourceSection,
    StudyTarget,
    User,
)
from .events import learning_event
from .targets import concept_weights, latest_profile, scope_concepts

SIZE = 5
SELF_CHECKS = ("got_it", "partly", "missed")
# Last grade -> place in the order: almost solid first (ADR-014 amendment, 2026-12-02).
_GRADE_RANK = {2: 0, 3: 1, None: 2, 1: 3}


def local_today(user: User, now: datetime) -> date:
    return now.astimezone(ZoneInfo(user.timezone)).date()


def _day_start(user: User, now: datetime) -> datetime:
    tz = ZoneInfo(user.timezone)
    d = now.astimezone(tz).date()
    return datetime(d.year, d.month, d.day, tzinfo=tz)


def is_exam_day(user: User, target: StudyTarget, now: datetime) -> bool:
    return target.deleted_at is None and target.status == "upcoming" and target.due_date == local_today(user, now)


def _question(db: Session, user: User, concept_id: uuid.UUID, since: datetime) -> Question | None:
    """One Bloom 1-2 question of the concept: open first, the one answered longest ago, none answered today."""
    last = (
        select(Attempt.question_id, func.max(Attempt.submitted_at).label("at"))
        .where(Attempt.user_id == user.id)
        .group_by(Attempt.question_id)
        .subquery()
    )
    for kind in ("open", "mcq"):
        row = db.execute(
            select(Question)
            .join(QuestionConcept, QuestionConcept.question_id == Question.id)
            .outerjoin(last, last.c.question_id == Question.id)
            .where(
                QuestionConcept.concept_id == concept_id,
                Question.user_id == user.id,
                Question.question_type.in_(("mcq", "multi") if kind == "mcq" else (kind,)),
                Question.bloom_level <= 2,
                *([Question.options.is_not(None)] if kind == "mcq" else []),
                (last.c.at.is_(None)) | (last.c.at < since),
            )
            .order_by(last.c.at.asc().nulls_first(), Question.created_at.desc())
            .limit(1)
        ).first()
        if row:
            return row[0]
    return None


def pick(db: Session, user: User, target: StudyTarget, now: datetime) -> list[tuple[Concept, Question]]:
    scope = scope_concepts(db, target)
    if not scope:
        return []
    concepts = {
        c.id: c
        for c in db.scalars(
            select(Concept).where(Concept.id.in_(scope), Concept.user_id == user.id, Concept.deleted_at.is_(None))
        )
    }
    states = {
        s.concept_id: s
        for s in db.scalars(
            select(ReviewState).where(ReviewState.user_id == user.id, ReviewState.concept_id.in_(list(concepts)))
        )
    }
    weights = concept_weights(latest_profile(db, target.id))
    ranked: list[tuple[tuple[float, int, str], Concept]] = []
    for cid, state in states.items():
        concept = concepts.get(cid)
        if concept is None:
            continue
        grade = state.due_reason.get("grade")
        grade = grade if isinstance(grade, int) else None
        if grade not in _GRADE_RANK:
            continue  # Transfer is already there; No evidence is not a warm-up
        weight = weights.get(str(cid), 1.0)
        if grade == 1 and weight <= 1.0:
            continue
        ranked.append(((-weight, _GRADE_RANK[grade], concept.term.lower()), concept))
    ranked.sort(key=lambda r: r[0])
    since = _day_start(user, now)
    out: list[tuple[Concept, Question]] = []
    fragile = 0
    for (_, rank, _), concept in ranked:
        if rank == _GRADE_RANK[1]:
            if fragile:
                continue
        question = _question(db, user, concept.id, since)
        if question is None:
            continue
        fragile += rank == _GRADE_RANK[1]
        out.append((concept, question))
        if len(out) == SIZE:
            break
    return out


def _run_today(db: Session, user: User, target: StudyTarget, now: datetime) -> ReviewRun | None:
    return db.scalar(
        select(ReviewRun)
        .where(
            ReviewRun.user_id == user.id,
            ReviewRun.kind == "warm_up",
            ReviewRun.target_id == target.id,
            ReviewRun.started_at >= _day_start(user, now),
        )
        .order_by(ReviewRun.started_at.desc())
        .limit(1)
    )


def start(db: Session, user: User, target: StudyTarget, now: datetime, request_id: str) -> dict[str, Any]:
    """Today's warm-up for the exam (continued when open, shown as it ended when done), or a new one. ``run`` is
    None when nothing can be asked. Only on the day of the exam."""
    from . import review_runs

    if not is_exam_day(user, target, now):
        raise ApiError(409, "not_exam_day", "A warm-up is only offered on the day of the exam.")
    run = _run_today(db, user, target, now)
    if run is not None:  # one warm-up a day: continued while open, shown as it ended once done
        if run.ended_at is None:
            run.last_active_at = now
        return {"run": review_runs.view(db, user, run, now), "started": False}
    stale = db.scalar(
        select(ReviewRun)
        .where(
            ReviewRun.user_id == user.id,
            ReviewRun.course_id == target.course_id,
            ReviewRun.kind == "warm_up",
            ReviewRun.ended_at.is_(None),
        )
        .with_for_update()
    )
    if stale is not None:  # an earlier exam's warm-up that was never ended
        stale.ended_at, stale.end_reason = now, "expired"
        db.flush()
    picked = pick(db, user, target, now)
    if not picked:
        return {"run": None, "started": False}
    run = ReviewRun(
        user_id=user.id,
        course_id=target.course_id,
        kind="warm_up",
        target_id=target.id,
        without_question=[],
        started_at=now,
        last_active_at=now,
    )
    db.add(run)
    db.flush()
    for position, (concept, question) in enumerate(picked):
        db.add(ReviewRunItem(run_id=run.id, position=position, concept_id=concept.id, question_id=question.id))
    learning_event(
        db,
        user_id=user.id,
        entity_type="review_run",
        entity_id=run.id,
        event_type="warm_up.started",
        payload={"target_id": str(target.id), "questions": len(picked)},
        request_id=request_id,
    )
    db.flush()
    return {"run": review_runs.view(db, user, run, now), "started": True}


def self_check(
    db: Session, user: User, run: ReviewRun, position: int, value: str, now: datetime, request_id: str
) -> None:
    if run.kind != "warm_up":
        raise ApiError(409, "not_warm_up", "Only a warm-up asks how it went.")
    item = db.get(ReviewRunItem, (run.id, position))
    if item is None or item.attempt_id is None:
        raise ApiError(409, "not_answered", "Answer the question first.")
    if value not in SELF_CHECKS:
        raise ApiError(422, "invalid_self_check", "Choose got it, partly or missed it.")
    item.self_check = value
    run.last_active_at = now
    learning_event(
        db,
        user_id=user.id,
        entity_type="review_run",
        entity_id=run.id,
        event_type="warm_up.self_check",
        payload={"position": position, "attempt_id": str(item.attempt_id), "self_check": value},
        request_id=request_id,
    )
    db.flush()


def key_points(db: Session, question: Question) -> dict[str, Any]:
    """What a warm-up shows after an answer: the question's expected points and where they come from."""
    points = [str(p) for p in (question.rubric or {}).get("expected_points", []) if str(p).strip()][:8]
    sources: list[str] = []
    ids: list[uuid.UUID] = []
    for ref in question.source_refs or []:
        try:
            ids.append(uuid.UUID(str(ref)))
        except ValueError:
            continue
    if ids:
        rows = db.execute(
            select(SourceSection.citation_label, Source.filename)
            .join(Source, Source.id == SourceSection.source_id)
            .where(SourceSection.id.in_(ids[:5]), Source.deleted_at.is_(None))
        ).all()
        sources = [f"{filename.rsplit('.', 1)[0]}, {label}" for label, filename in rows]
    return {"key_points": points, "sources": sources}


def paper_counts(db: Session, target_id: uuid.UUID) -> dict[str, tuple[int, int]]:
    """Per concept: on how many of the exam's past papers (those used for their topics) it appears, out of how many,
    from the latest exam profile. Only topics that name their papers count; nothing is guessed."""
    profile = latest_profile(db, target_id)
    if profile is None or profile.version < 2:
        return {}
    counted = {
        str(p.get("label"))
        for p in profile.papers or []
        if isinstance(p, dict) and p.get("label") and p.get("use", "style_and_topics") == "style_and_topics"
    }
    if not counted:
        return {}
    out: dict[str, tuple[int, int]] = {}
    for t in profile.topics or []:
        if not isinstance(t, dict) or t.get("style_only"):
            continue
        on = len({str(x) for x in t.get("papers") or []} & counted)
        if not on:
            continue
        for cid in t.get("concept_ids") or []:
            if on > out.get(str(cid), (0, 0))[0]:
                out[str(cid)] = (on, len(counted))
    return out


def today_view(db: Session, user: User, target: StudyTarget, now: datetime, minutes_each: float) -> dict[str, Any]:
    """For Today: what the warm-up would ask (or is asking), about how long, and how it went once done."""
    run = _run_today(db, user, target, now)
    if run is not None:
        rows = db.execute(
            select(ReviewRunItem, Concept.term)
            .join(Concept, Concept.id == ReviewRunItem.concept_id)
            .where(ReviewRunItem.run_id == run.id)
            .order_by(ReviewRunItem.position)
        ).all()
        items = [{"concept_id": str(i.concept_id), "term": term} for i, term in rows]
        done = None
        if run.ended_at is not None:
            done = {
                "answered": sum(1 for i, _ in rows if i.attempt_id is not None),
                "got_it": sum(1 for i, _ in rows if i.self_check == "got_it"),
                "not_yet": [term for i, term in rows if i.self_check in ("partly", "missed")],
                "total": len(rows),
            }
        return {
            "items": items,
            "minutes": round(len(items) * minutes_each),
            "run_id": str(run.id),
            "done": done,
        }
    picked = pick(db, user, target, now)
    return {
        "items": [{"concept_id": str(c.id), "term": c.term} for c, _ in picked],
        "minutes": round(len(picked) * minutes_each),
        "run_id": None,
        "done": None,
    }


def for_chat(db: Session, user: User, target: StudyTarget, now: datetime) -> dict[str, Any]:
    """The warm-up for an assistant's chat (2026-12-06): the same short questions, read-only. When the learner already
    started today's warm-up in the app, its questions and which are answered; otherwise the ones it would pick. The
    assistant asks them one by one and saves each answer like any chat answer (it is graded as usual)."""
    if not is_exam_day(user, target, now):
        raise ApiError(409, "not_exam_day", "A warm-up is only offered on the day of the exam.")
    run = _run_today(db, user, target, now)
    if run is not None:
        rows = db.execute(
            select(ReviewRunItem, Concept, Question)
            .join(Concept, Concept.id == ReviewRunItem.concept_id)
            .join(Question, Question.id == ReviewRunItem.question_id)
            .where(ReviewRunItem.run_id == run.id)
            .order_by(ReviewRunItem.position)
        ).all()
        picked = [(c, q, i.attempt_id is not None) for i, c, q in rows]
    else:
        picked = [(c, q, False) for c, q in pick(db, user, target, now)]
    return {
        "target_id": str(target.id),
        "in_the_app": None if run is None else {"run_id": str(run.id), "ended": run.ended_at is not None},
        "questions": [
            {
                "concept_id": str(c.id),
                "term": c.term,
                "question_id": str(q.id),
                "prompt": q.prompt,
                "bloom_level": q.bloom_level,
                "question_type": q.question_type,
                "options": q.options,
                "answered_in_the_app": answered,
            }
            for c, q, answered in picked
        ],
    }
