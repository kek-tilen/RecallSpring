"""A course's exam style for questions with several correct options (F2, 2026-12-05).

The rule and the count display are course defaults. An assistant suggests them from an old paper with evidence
(``record_exam_profile`` ``select_all``); they apply when the learner confirms that analysis or the suggestion in the
app, or sets them by hand. Changes apply to answers from now on: each grade keeps the rule it was made with.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from ..learning import select_all
from ..models import Course, Question, User
from ..schemas import SelectAllStyleIn
from .events import audit


def rule(course: Course | None) -> str:
    return (course.select_all_rule if course else None) or select_all.DEFAULT_RULE


def count_display(course: Course | None, question: Question | None = None) -> str:
    """The question's own count display, else the course's, else hidden."""
    own = (question.rubric or {}).get("count_display") if question is not None else None
    return own or (course.select_all_count if course else None) or select_all.DEFAULT_COUNT


def view(course: Course) -> dict[str, Any]:
    return {
        "rule": rule(course),
        "count_display": count_display(course),
        "set": course.select_all_rule is not None,
        "suggestion": course.select_all_suggestion,
    }


def suggest(
    db: Session,
    user: User,
    course: Course,
    style: SelectAllStyleIn,
    profile_id: uuid.UUID,
    paper: str | None,
    now: datetime,
    request_id: str | None,
) -> None:
    """An assistant's suggestion from an old paper; kept until the learner confirms or sets it aside."""
    course.select_all_suggestion = {
        "rule": style.rule,
        "count_display": style.count_display,
        "evidence": style.evidence,
        "paper": paper,
        "profile_id": str(profile_id),
        "suggested_at": now.isoformat(),
    }
    audit(
        db,
        actor_id=user.id,
        action="course.exam_style_suggested",
        target_type="course",
        target_id=course.id,
        details={"rule": style.rule, "count_display": style.count_display, "profile_id": str(profile_id)},
        request_id=request_id,
    )


def set_style(
    db: Session, user: User, course: Course, rule_: str, count: str, via: str, request_id: str | None
) -> None:
    before = {"rule": rule(course), "count_display": count_display(course)}
    course.select_all_rule = rule_
    course.select_all_count = count
    course.select_all_suggestion = None
    audit(
        db,
        actor_id=user.id,
        action="course.exam_style_set",
        target_type="course",
        target_id=course.id,
        details={"before": before, "after": {"rule": rule_, "count_display": count}, "via": via},
        request_id=request_id,
    )


def apply_suggestion_of(db: Session, user: User, course: Course, profile_id: uuid.UUID, request_id: str | None) -> bool:
    """When the learner confirms an exam analysis, its suggestion (if still waiting) applies too."""
    pending = course.select_all_suggestion
    if not pending or pending.get("profile_id") != str(profile_id):
        return False
    set_style(db, user, course, pending["rule"], pending["count_display"], "confirmed_analysis", request_id)
    return True


def dismiss(db: Session, user: User, course: Course, request_id: str | None) -> None:
    if course.select_all_suggestion is None:
        return
    course.select_all_suggestion = None
    audit(
        db,
        actor_id=user.id,
        action="course.exam_style_suggestion_dismissed",
        target_type="course",
        target_id=course.id,
        details={},
        request_id=request_id,
    )
