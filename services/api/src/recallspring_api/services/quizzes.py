"""Exam simulations (kolokvij practice): several questions in one form, drafts, persist-first submission,
deterministic grading of multiple-choice items and a points summary. Open answers are graded by Claude.

Retakes (2026-11-26, migration 0036): a submitted simulation can be taken again, all of it or only the
questions without full points. A retake is a new version that reuses the same questions; earlier versions stay as
they were and a per-question comparison shows every version. The first version stays the benchmark; later versions
are "seen questions". A retake submitted the same day as an earlier version is practice only (``same_day_practice``):
graded and shown, but out of the review schedule and the Bloom ramp (services/quiz_filters.py)."""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import clock
from ..errors import ApiError, not_found
from ..learning import select_all
from ..models import (
    Attempt,
    Concept,
    Course,
    Question,
    QuestionConcept,
    Quiz,
    QuizItem,
    StudySession,
    StudyTarget,
    User,
)
from ..schemas import ClosedQuestionPatch, QuizAnswer, QuizIn
from . import assistants, check_first, exam_style
from .attempts import add_assessment, assessments_for, create_attempt
from .events import audit, learning_event
from .learning import mark, require_studied
from .reviews import concept_ids_for_question, effective_assessment, recompute
from .sources import parse_refs, sections_in_course

MCQ_RUBRIC = "mcq-key-v1"
CLOSED = ("mcq", "multi")


def grade_multi(
    db: Session,
    user: User,
    attempt: Attempt,
    question: Question,
    course: Course | None,
    ticked: list[str],
    guessing: bool,
    *,
    review: bool,
) -> None:
    """Grade a select-all answer from the key with the course's rule at this moment (F2). The grade keeps the rule
    and the count display in ``rubric_scores``; a later change of either never regrades it."""
    keys = {o["key"]: o["text"] for o in (question.options or [])}
    correct = list((question.rubric or {}).get("correct_options", []))
    rule = exam_style.rule(course)
    count = exam_style.count_display(course, question)
    value = select_all.score(rule, correct, ticked)
    attempt.selected_options = ticked
    attempt.guessing = guessing
    add_assessment(
        db,
        user_id=user.id,
        attempt=attempt,
        data={
            "rubric_version": select_all.REVIEW_RUBRIC if review else select_all.RUBRIC,
            "status": "final",
            "grade": select_all.grade(value, review=review),
            # A guess never lengthens a review interval (low confidence) and never counts as known.
            "confidence": "low" if guessing else ("medium" if value >= 0.999 else "high"),
            "feedback": select_all.feedback(rule, count, correct, ticked, keys)
            + (" You marked it as a guess, so it does not count as known." if guessing else ""),
            "rubric_scores": select_all.scores_record(rule, count, correct, ticked),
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


def _check_concepts(db: Session, user_id: uuid.UUID, course_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
    found = set(
        db.scalars(
            select(Concept.id).where(
                Concept.id.in_(ids),
                Concept.user_id == user_id,
                Concept.course_id == course_id,
                Concept.deleted_at.is_(None),
            )
        )
    )
    if found != set(ids):
        raise ApiError(404, "not_found", "One or more concepts were not found in this course.")


def create_quiz(db: Session, user: User, payload: QuizIn, provenance: dict[str, Any]) -> Quiz:
    course = db.get(Course, payload.course_id)
    if course is None or course.user_id != user.id or course.deleted_at is not None:
        raise not_found("Course")
    if payload.target_id is not None:
        target = db.get(StudyTarget, payload.target_id)
        if target is None or target.user_id != user.id or target.course_id != payload.course_id:
            raise not_found("Study target")
    if payload.session_id is not None:
        session = db.get(StudySession, payload.session_id)
        if session is None or session.user_id != user.id:
            raise not_found("Session")
    if payload.mode == "practice":  # learning first (ADR-006): no practice simulation on unstudied material
        require_studied(db, user.id, [cid for item in payload.items for cid in item.concept_ids])
    check_first.require_within_limit(db, user.id, payload.course_id, [item.bloom_level for item in payload.items])
    now = clock.now()
    quiz = Quiz(
        user_id=user.id,
        course_id=payload.course_id,
        target_id=payload.target_id,
        session_id=payload.session_id,
        title=payload.title,
        time_limit_minutes=payload.time_limit_minutes,
        mode=payload.mode,
        provenance=provenance,
        created_at=now,
    )
    db.add(quiz)
    db.flush()
    for position, item in enumerate(payload.items, start=1):
        _check_concepts(db, user.id, payload.course_id, item.concept_ids)
        sections_in_course(db, user.id, payload.course_id, parse_refs(item.source_refs))
        rubric: dict[str, Any] = {"expected_points": item.expected_points}
        options = None
        if item.type == "mcq":
            keys = [o.key for o in item.options]
            if len(keys) < 2 or len(set(keys)) != len(keys) or item.correct_option not in keys:
                raise ApiError(
                    422,
                    "invalid_mcq",
                    f"Item {position}: give 2-8 options with unique keys and the correct option among them.",
                )
            options = [o.model_dump() for o in item.options]
            rubric["correct_option"] = item.correct_option
        elif item.type == "multi":
            options, rubric_extra = _multi_key(
                position, item.options, item.correct_options, item.count_display, item.points, course
            )
            rubric.update(rubric_extra)
        elif item.options or item.correct_option or item.correct_options:
            raise ApiError(422, "invalid_item", f"Item {position}: open questions have no options.")
        elif not [p for p in item.expected_points if p.strip()]:
            # The learner checks an open answer against them when no assistant is available (self-assessment).
            raise ApiError(422, "invalid_item", f"Item {position}: open questions need expected_points.")
        question = Question(
            user_id=user.id,
            course_id=payload.course_id,
            bloom_level=item.bloom_level,
            prompt=item.prompt,
            rubric=rubric,
            source_refs=item.source_refs,
            question_type=item.type,
            options=options,
            provenance={**provenance, "quiz_id": str(quiz.id), "style": item.style},
            created_at=now,
        )
        db.add(question)
        db.flush()
        for cid in dict.fromkeys(item.concept_ids):
            db.add(QuestionConcept(question_id=question.id, concept_id=cid))
        db.add(QuizItem(quiz_id=quiz.id, position=position, question_id=question.id, points=item.points))
    db.flush()
    learning_event(
        db,
        user_id=user.id,
        entity_type="quiz",
        entity_id=quiz.id,
        event_type="quiz.created",
        payload={"items": len(payload.items), **provenance},
        request_id=None,
    )
    return quiz


def _multi_key(
    position: int,
    options: list[Any],
    correct: list[str],
    count: str | None,
    points: int,
    course: Course | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Check a select-all item (F2): 2-8 options with unique keys, 1 or more correct ones among them, fewer than all.
    With the count shown via points, the points must be one per correct option, so they do not mislead."""
    keys = [o.key for o in options]
    right = list(dict.fromkeys(correct))
    if len(keys) < 2 or len(set(keys)) != len(keys) or not right or any(k not in keys for k in right):
        raise ApiError(
            422,
            "invalid_multi",
            f"Item {position}: give 2-8 options with unique keys and the correct options (correct_options) among them.",
        )
    if len(right) == len(keys):
        raise ApiError(422, "invalid_multi", f"Item {position}: not every option can be correct.")
    shown = count or exam_style.count_display(course)
    if shown == "points" and points != len(right):
        raise ApiError(
            422,
            "points_reveal_count",
            f"Item {position}: this course shows the number of correct options through the points, one per correct "
            f"option, so give it {len(right)} points (it has {points}), or set count_display for this question.",
        )
    rubric: dict[str, Any] = {"correct_options": sorted(right)}
    if count is not None:
        rubric["count_display"] = count
    return [o.model_dump() for o in options], rubric


def _items(db: Session, quiz: Quiz) -> list[tuple[QuizItem, Question]]:
    return [
        (item, question)
        for item, question in db.execute(
            select(QuizItem, Question)
            .join(Question, Question.id == QuizItem.question_id)
            .where(QuizItem.quiz_id == quiz.id)
            .order_by(QuizItem.position)
        )
    ]


def deadline(quiz: Quiz) -> datetime | None:
    if quiz.time_limit_minutes and quiz.opened_at:
        return quiz.opened_at + timedelta(minutes=quiz.time_limit_minutes)
    return None


def form_view(db: Session, quiz: Quiz) -> dict[str, Any]:
    """What the learner's form needs. Answer keys and rubrics are only included after submission."""
    submitted = quiz.status == "submitted"
    course = db.get(Course, quiz.course_id)
    view: dict[str, Any] = {
        "quiz_id": str(quiz.id),
        "title": quiz.title,
        "status": quiz.status,
        "mode": quiz.mode,
        "version": quiz.version,
        "retake_of": str(quiz.retake_of) if quiz.retake_of else None,
        "time_limit_minutes": quiz.time_limit_minutes,
        "opened_at": quiz.opened_at.isoformat() if quiz.opened_at else None,
        "deadline": deadline(quiz).isoformat() if deadline(quiz) else None,
        "draft": quiz.draft.get("answers", {}),
        "draft_saved_at": quiz.draft_saved_at.isoformat() if quiz.draft_saved_at else None,
        "draft_revision": quiz.draft_revision,
        "items": [_form_item(item, q, course, submitted) for item, q in _items(db, quiz)],
    }
    if submitted:
        view["results"] = results_view(db, quiz, for_learner=True)
    return view


def _form_item(item: QuizItem, q: Question, course: Course | None, submitted: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "question_id": str(q.id),
        "position": item.position,
        "type": q.question_type,
        "prompt": q.prompt,
        "options": q.options,
        "points": item.points,
        "bloom_level": q.bloom_level,
    }
    if q.question_type == "multi":
        # F2: with the count hidden, a question's points wait until it is answered, so they do not give it away.
        count = exam_style.count_display(course, q)
        out["count_display"] = count
        out["select"] = len((q.rubric or {}).get("correct_options", [])) if count == "shown" else None
        out["points_hidden"] = count == "hidden" and not submitted
    return out


def mark_opened(quiz: Quiz) -> None:
    if quiz.opened_at is None and quiz.status == "open":
        quiz.opened_at = clock.now()


def _answers_map(answers: list[QuizAnswer]) -> dict[str, dict[str, Any]]:
    return {str(a.question_id): a.model_dump(mode="json", exclude={"question_id"}) for a in answers}


def _seconds(value: Any) -> int | None:
    """Time on one question of the form (ADR-014 §3), kept with the draft so a reload does not lose it."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 7200 else None


def save_draft(quiz: Quiz, answers: list[QuizAnswer], base_revision: int | None = None) -> None:
    """Replace the draft. With ``base_revision`` the draft must not have changed since that revision."""
    if quiz.status != "open":
        raise ApiError(409, "quiz_submitted", "This simulation was already submitted.")
    if base_revision is not None and base_revision != quiz.draft_revision:
        raise ApiError(
            409,
            "draft_changed",
            "Your answers were saved from somewhere else in the meantime.",
            details={"draft": quiz.draft.get("answers", {}), "revision": quiz.draft_revision},
        )
    quiz.draft = {"answers": _answers_map(answers)}
    quiz.draft_revision += 1
    quiz.draft_saved_at = clock.now()


def submit(
    db: Session,
    user: User,
    quiz: Quiz,
    client_request_id: uuid.UUID,
    answers: list[QuizAnswer],
    request_id: str,
    *,
    captured_via: str = "answer_form",
) -> None:
    """Persist every answer exactly (one transaction), then grade multiple-choice items from the hidden key.
    Items left empty count as "I don't know"."""
    if quiz.status == "submitted":
        return
    if quiz.retake_of is not None:
        # The same day as an earlier version: practice on seen questions, out of the schedule (2026-11-26).
        tz = ZoneInfo(user.timezone)
        today = clock.now().astimezone(tz).date()
        quiz.same_day_practice = any(
            q.submitted_at is not None and q.submitted_at.astimezone(tz).date() == today
            for q in family(db, quiz)
            if q.id != quiz.id
        )
        db.flush()
    items = _items(db, quiz)
    known = {str(q.id) for _, q in items}
    given = _answers_map(answers)
    if set(given) - known:
        raise ApiError(422, "unknown_question", "An answer refers to a question that is not in this simulation.")
    merged = {**quiz.draft.get("answers", {}), **given}
    now = clock.now()
    course = db.get(Course, quiz.course_id)
    for _, question in items:
        answer = merged.get(str(question.id), {})
        option = answer.get("option")
        text = answer.get("text") or ""
        ticked: list[str] = []
        if question.question_type == "multi":
            keys = {o["key"]: o["text"] for o in (question.options or [])}
            ticked = sorted(set(answer.get("options") or []))
            if any(k not in keys for k in ticked):
                raise ApiError(422, "invalid_option", "An answer ticks an option that does not exist.")
            answered = bool(ticked) and not answer.get("dont_know")
            answer_text = "; ".join(f"{k}) {keys[k]}" for k in ticked) if answered else ""
            guessing = answered and bool(answer.get("guessing"))
        elif question.question_type == "mcq":
            keys = {o["key"]: o["text"] for o in (question.options or [])}
            if option is not None and option not in keys:
                raise ApiError(422, "invalid_option", "An answer selects an option that does not exist.")
            answered = option is not None and not answer.get("dont_know")
            answer_text = f"{option}) {keys[option]}" if answered else ""
            guessing = answered and bool(answer.get("guessing"))
        else:
            answered = bool(text.strip()) and not answer.get("dont_know")
            answer_text = text if answered else ""
            # An open answer is never a guess; "Unsure" is kept in the same column and graded normally.
            guessing = answered and bool(answer.get("unsure"))
        attempt = create_attempt(
            db,
            user=user,
            question=question,
            session_id=quiz.session_id,
            client_request_id=uuid.uuid5(client_request_id, str(question.id)),
            kind="answer" if answered else "dont_know",
            answer_text=answer_text,
            answer_mode="closed_notes",
            captured_via=captured_via,
            request_id=request_id,
            answer_seconds=_seconds(answer.get("answer_seconds")),
            counts_for_schedule=quiz.mode != "diagnostic" and not quiz.same_day_practice,
        )
        attempt.quiz_id = quiz.id
        attempt.guessing = guessing
        if question.question_type == "multi" and answered:
            grade_multi(db, user, attempt, question, course, ticked, guessing, review=False)
            recompute(db, user, concept_ids_for_question(db, question.id), now)
        if question.question_type == "mcq" and answered:
            attempt.selected_option = option
            correct = question.rubric.get("correct_option")
            right = option == correct
            add_assessment(
                db,
                user_id=user.id,
                attempt=attempt,
                data={
                    "rubric_version": MCQ_RUBRIC,
                    "status": "final",
                    "grade": 3 if right else 0,
                    # A guess never lengthens a review interval (low confidence) and never counts as known.
                    "confidence": "low" if guessing else ("medium" if right else "high"),
                    "feedback": (
                        f"Correct: {option}) {keys[option]}."
                        if right
                        else f"You chose {option}); the correct answer is {correct}) {keys[correct]}."
                    )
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
    quiz.status = "submitted"
    quiz.submitted_at = now
    learning_event(
        db,
        user_id=user.id,
        entity_type="quiz",
        entity_id=quiz.id,
        event_type="quiz.submitted",
        payload={
            "items": len(items),
            "mode": quiz.mode,
            "version": quiz.version,
            "same_day_practice": quiz.same_day_practice,
        },
        request_id=request_id,
    )
    if quiz.mode == "diagnostic":
        apply_diagnostic(db, user, quiz, request_id)


def apply_diagnostic(db: Session, user: User, quiz: Quiz, request_id: str | None) -> list[dict[str, Any]]:
    """Check first (services/check_first.py): a concept shown in the check (at least one full green) is marked
    *known* and gets rare reviews; partly shown and not shown concepts stay to be learned. Concepts with an open
    answer still to grade wait. Called after submission and after each grade."""
    if quiz.mode != "diagnostic":
        return []
    concept_ids = list(
        dict.fromkeys(cid for _, question in _items(db, quiz) for cid in concept_ids_for_question(db, question.id))
    )
    shown = check_first.results(db, user.id, concept_ids, quiz.id)
    known_ids = [cid for cid, r in shown.items() if r["result"] == "green"]
    concepts = list(db.scalars(select(Concept).where(Concept.id.in_(known_ids)))) if known_ids else []
    marked = mark(db, user, concepts, "known", "diagnostic", request_id)
    # A concept only marked "known" (never studied in a session) that the check did not show comes back to the
    # front: it is learned first again. Studied concepts stay studied and get practice instead.
    missed = [cid for cid, r in shown.items() if r["result"] in ("yellow", "red")]
    reopen = (
        list(db.scalars(select(Concept).where(Concept.id.in_(missed), Concept.study_status == "known")))
        if missed
        else []
    )
    marked += mark(db, user, reopen, "not_studied", "diagnostic", request_id)
    recompute(db, user, concept_ids, clock.now())
    return marked


def results_view(db: Session, quiz: Quiz, *, for_learner: bool = False) -> dict[str, Any]:
    """Per-item answers, grades and points. Open items wait for Claude's grade (``pending``)."""
    attempts = {a.question_id: a for a in db.scalars(select(Attempt).where(Attempt.quiz_id == quiz.id))}
    out_items = []
    earned = 0.0
    max_points = 0
    pending = 0
    for item, question in _items(db, quiz):
        max_points += item.points
        attempt = attempts.get(question.id)
        eff = effective_assessment(assessments_for(db, attempt.id)) if attempt else None
        points: float | None
        if attempt is None:
            points = None
        elif eff is None:
            points = None
            pending += 1
        elif (eff.rubric_scores or {}).get("kind") == "select_all":  # also after the question was edited (F2)
            points = round(item.points * float((eff.rubric_scores or {}).get("score", 0)), 2)
        elif question.question_type == "mcq":
            points = float(item.points) if (eff.grade or 0) >= 3 else 0.0
        else:
            points = round(item.points * (eff.grade or 0) / 4, 2)
        if points is not None:
            earned += points
        entry: dict[str, Any] = {
            "position": item.position,
            "question_id": str(question.id),
            "attempt_id": str(attempt.id) if attempt else None,
            "type": question.question_type,
            "prompt": question.prompt,
            "options": question.options,
            "points": item.points,
            "earned": points,
            "answer": attempt.answer_text if attempt else None,
            "kind": attempt.kind if attempt else None,
            "guessing": bool(attempt and attempt.guessing and question.question_type in CLOSED),
            "unsure": bool(attempt and attempt.guessing and question.question_type not in CLOSED),
            "grade": eff.grade if eff else None,
            "assessment_status": eff.status if eff else None,
            "feedback": eff.feedback if eff else None,
            "graded_by": (eff.evaluator_kind if eff else None),
            "grader": assistants.grader(eff.evaluator_kind, eff.provider, eff.model) if eff else None,
            # Grading a simulation with the learner's own key (2026-12-04): where the answer stands, whether it can
            # be graded in the app (typed in RecallSpring, no photos) and why the last try failed.
            "status": attempt.status if attempt else None,
            "in_app": bool(
                attempt and attempt.kind == "answer" and attempt.captured_via == "app_ui" and not attempt.photo_ids
            ),
            "evaluation_error": attempt.last_evaluation_error if attempt else None,
        }
        if question.question_type == "mcq":
            entry["correct_option"] = question.rubric.get("correct_option")
        if question.question_type == "multi":
            entry["correct_options"] = question.rubric.get("correct_options", [])
            entry["selected_options"] = (attempt.selected_options or []) if attempt else []
            entry["count_display"] = question.rubric.get("count_display")  # null = the course's
        if eff is not None and (eff.rubric_scores or {}).get("kind") == "select_all":
            entry["scoring"] = eff.rubric_scores  # the rule and count display this grade was made with
        if not for_learner:
            entry["expected_points"] = question.rubric.get("expected_points", [])
            entry["source_refs"] = question.source_refs
        out_items.append(entry)
    return {
        "quiz_id": str(quiz.id),
        "title": quiz.title,
        "status": quiz.status,
        "submitted_at": quiz.submitted_at.isoformat() if quiz.submitted_at else None,
        "earned_points": round(earned, 2),
        "max_points": max_points,
        "pending_items": pending,
        "complete": pending == 0 and quiz.status == "submitted",
        "mode": quiz.mode,
        "version": quiz.version,
        "retake_of": str(quiz.retake_of) if quiz.retake_of else None,
        "seen_questions": quiz.version > 1,
        "same_day_practice": quiz.same_day_practice,
        "items": out_items,
        "note": (
            "Diagnostic pre-test: it shows what you already know and does not change your review schedule. "
            if quiz.mode == "diagnostic"
            else ""
        )
        + _retake_note(quiz)
        + "Open answers are graded by your assistant (an AI estimate you can challenge); multiple-choice items are "
        "graded by RecallSpring from the answer key.",
    }


# ---------------------------------------------------------------- editing a closed question (F2, 2026-12-05)


def edit_closed(
    db: Session, user: User, quiz: Quiz, question_id: uuid.UUID, payload: ClosedQuestionPatch, request_id: str | None
) -> None:
    """Change a closed question of this simulation: its text, options, correct options (one makes it a single
    choice, several a select-all question), its own count display and its points here. Answers already given keep
    their grades; the change is audited with what it was before."""
    pair = next(((item, q) for item, q in _items(db, quiz) if q.id == question_id), None)
    if pair is None:
        raise not_found("Question")
    item, question = pair
    if question.question_type not in CLOSED:
        raise ApiError(409, "not_closed", "Only questions with options can be edited here.")
    course = db.get(Course, quiz.course_id)
    before = {
        "prompt": question.prompt,
        "options": question.options,
        "rubric": dict(question.rubric or {}),
        "type": question.question_type,
        "points": item.points,
    }
    right = list(dict.fromkeys(payload.correct_options))
    rubric: dict[str, Any] = {k: v for k, v in (question.rubric or {}).items() if k == "expected_points"}
    if len(right) == 1:
        keys = [o.key for o in payload.options]
        if len(set(keys)) != len(keys) or right[0] not in keys:
            raise ApiError(422, "invalid_mcq", "Give options with unique keys and the correct option among them.")
        options = [o.model_dump() for o in payload.options]
        rubric["correct_option"] = right[0]
        question.question_type = "mcq"
    else:
        options, extra = _multi_key(1, payload.options, right, payload.count_display, payload.points, course)
        rubric.update(extra)
        question.question_type = "multi"
    rubric["edited_at"] = [*(question.rubric or {}).get("edited_at", []), clock.now().isoformat()]
    question.prompt = payload.prompt
    question.options = options
    question.rubric = rubric
    item.points = payload.points
    audit(
        db,
        actor_id=user.id,
        action="question.edited",
        target_type="question",
        target_id=question.id,
        details={"quiz_id": str(quiz.id), "before": before},
        request_id=request_id,
    )
    db.flush()


# ---------------------------------------------------------------- retakes (2026-11-26, migration 0036)

RETAKE_SCOPES = ("all", "not_full")


def _retake_note(quiz: Quiz) -> str:
    if quiz.version == 1:
        return ""
    note = f"Version {quiz.version}: the same questions again (seen questions); the first version stays the benchmark. "
    if quiz.same_day_practice:
        note += "Taken the same day as an earlier version, it is practice only: graded and shown, but it does not "
        note += "change your review schedule. "
    return note


def family(db: Session, quiz: Quiz) -> list[Quiz]:
    """The first version and all its retakes, oldest version first."""
    root_id = quiz.retake_of or quiz.id
    return list(
        db.scalars(select(Quiz).where(or_(Quiz.id == root_id, Quiz.retake_of == root_id)).order_by(Quiz.version))
    )


def retake(db: Session, user: User, source: Quiz, scope: str, origin: str, request_id: str | None) -> Quiz:
    """A new version with the same questions: every question of the first version ("all"), or only the questions of
    ``source`` without full points ("not_full"; every answer of ``source`` must be graded for that)."""
    if source.mode != "practice":
        raise ApiError(409, "not_a_simulation", "Only simulations can be retaken; a check is taken once.")
    if source.status != "submitted":
        raise ApiError(409, "quiz_not_submitted", "Submit this simulation before taking it again.")
    versions = family(db, source)
    root = versions[0]
    total = len(_items(db, root))
    items = _items(db, root)
    if scope == "not_full":
        items = _items(db, source)
        results = results_view(db, source)
        if results["pending_items"]:
            raise ApiError(
                409,
                "grading_pending",
                "Some answers still wait for a grade: retake every question, or wait until they are graded.",
            )
        missed = {i["question_id"] for i in results["items"] if (i["earned"] or 0) < i["points"]}
        items = [(item, q) for item, q in items if str(q.id) in missed]
        if not items:
            raise ApiError(409, "nothing_to_retake", "Every question has full points.")
    version = max(q.version for q in versions) + 1
    limit = root.time_limit_minutes
    if limit and len(items) < total:
        limit = max(1, math.ceil(limit * len(items) / total))
    now = clock.now()
    quiz = Quiz(
        user_id=user.id,
        course_id=source.course_id,
        target_id=source.target_id,
        title=f"{root.title[:180]} · version {version}",
        time_limit_minutes=limit,
        mode="practice",
        provenance={"created_via": origin, "retake_of": str(root.id), "from_version": source.version, "scope": scope},
        retake_of=root.id,
        version=version,
        created_at=now,
    )
    db.add(quiz)
    db.flush()
    for position, (item, question) in enumerate(items, start=1):
        db.add(QuizItem(quiz_id=quiz.id, position=position, question_id=question.id, points=item.points))
    db.flush()
    learning_event(
        db,
        user_id=user.id,
        entity_type="quiz",
        entity_id=quiz.id,
        event_type="quiz.retake_created",
        payload={"retake_of": str(root.id), "version": version, "scope": scope, "items": len(items), "origin": origin},
        request_id=request_id,
    )
    return quiz


def comparison(db: Session, quiz: Quiz) -> dict[str, Any] | None:
    """Every version of the simulation side by side, per question of the first version (None without retakes)."""
    versions = family(db, quiz)
    if len(versions) < 2:
        return None
    views = {q.id: results_view(db, q, for_learner=True) if q.status == "submitted" else None for q in versions}
    rows = []
    for item, question in _items(db, versions[0]):
        cells: list[dict[str, Any] | None] = []
        for q in versions:
            view = views[q.id]
            entry = next((i for i in view["items"] if i["question_id"] == str(question.id)), None) if view else None
            cells.append(
                {
                    "version": q.version,
                    "quiz_id": str(q.id),
                    "earned": entry["earned"],
                    "grade": entry["grade"],
                    "kind": entry["kind"],
                    "assessment_status": entry["assessment_status"],
                }
                if entry
                else None
            )
        rows.append(
            {
                "position": item.position,
                "question_id": str(question.id),
                "prompt": question.prompt,
                "points": item.points,
                "versions": cells,
            }
        )
    return {
        "benchmark_quiz_id": str(versions[0].id),
        "versions": [
            {
                "version": q.version,
                "quiz_id": str(q.id),
                "status": q.status,
                "scope": (q.provenance or {}).get("scope", "first"),
                "submitted_at": q.submitted_at.isoformat() if q.submitted_at else None,
                "earned_points": views[q.id]["earned_points"] if views[q.id] else None,
                "max_points": views[q.id]["max_points"] if views[q.id] else None,
                "pending_items": views[q.id]["pending_items"] if views[q.id] else None,
                "same_day_practice": q.same_day_practice,
            }
            for q in versions
        ],
        "questions": rows,
    }
