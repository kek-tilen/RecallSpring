"""Results search (2026-11-30): find a simulation or an answer after a semester.

Both views of Results are searched and filtered on the server and come a page at a time, so nothing older than the
first page is out of reach. Matching ignores case and accents ("resitev" finds "rešitev"); every word of the query
must appear. The data of one learner is small (hundreds of simulations, a few thousand answers), so the candidates
are narrowed in SQL (owner, course, time) and the text and grade filters run here.
"""

from __future__ import annotations

import unicodedata
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Assessment, Attempt, Course, Question, Quiz, QuizItem, User
from .overview import attempt_rows, quiz_summary
from .reviews import effective_assessment

MAX_QUERY = 200
WHEN_DAYS = {"7d": 7, "30d": 30}
SCORES = ("low", "mid", "high")  # under 50 %, 50-79 %, 80 % or more
KINDS = ("practice", "diagnostic")


def fold(text: str) -> str:
    """Lower case without accents: the form both the query and the text are compared in."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def words(query: str | None) -> list[str]:
    return fold(query or "")[:MAX_QUERY].split()


def matches(terms: list[str], *texts: str | None) -> bool:
    hay = " ".join(fold(t) for t in texts if t)
    return all(t in hay for t in terms)


def since(when: str | None, now: datetime) -> datetime | None:
    days = WHEN_DAYS.get(when or "")
    return now - timedelta(days=days) if days else None


def _snippet(terms: list[str], prompts: list[str]) -> str | None:
    """The question that holds the most words of the query, for the row's second line."""
    best, hits = None, 0
    for p in prompts:
        f = fold(p)
        n = sum(1 for t in terms if t in f)
        if n > hits:
            best, hits = p, n
    return best


def _score_band(earned: float | None, most: float | None) -> str | None:
    if earned is None or not most:
        return None
    share = earned / most
    return "high" if share >= 0.8 else "mid" if share >= 0.5 else "low"


# ---------------------------------------------------------------- simulations


def simulations(
    db: Session,
    user: User,
    now: datetime,
    *,
    course_id: uuid.UUID | None,
    q: str | None,
    kind: str | None,
    score: str | None,
    when: str | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    """Simulations grouped with their retakes (a family), newest change first. Filters apply to the family: Kind and
    Score to its first version (the benchmark), When to its newest version, the search to every version's title and
    questions. ``items`` holds every version of the families on this page."""
    stmt = (
        select(Quiz)
        .join(Course, Course.id == Quiz.course_id)
        .where(Quiz.user_id == user.id, Course.deleted_at.is_(None))
        .order_by(Quiz.created_at)
    )
    if course_id is not None:
        stmt = stmt.where(Quiz.course_id == course_id)
    quizzes = list(db.scalars(stmt))
    by_id = {x.id: x for x in quizzes}

    def root(x: Quiz) -> Quiz:
        at = x
        for _ in range(50):
            if at.retake_of is None or at.retake_of not in by_id:
                break
            at = by_id[at.retake_of]
        return at

    families: dict[uuid.UUID, list[Quiz]] = {}
    for x in quizzes:
        families.setdefault(root(x).id, []).append(x)

    terms = words(q)
    prompts: dict[uuid.UUID, list[str]] = {}
    if terms and quizzes:
        for quiz_id, prompt in db.execute(
            select(QuizItem.quiz_id, Question.prompt)
            .join(Question, Question.id == QuizItem.question_id)
            .where(QuizItem.quiz_id.in_(list(by_id)))
            .order_by(QuizItem.quiz_id, QuizItem.position)
        ).all():
            prompts.setdefault(quiz_id, []).append(prompt)

    start = since(when, now)
    kept: list[tuple[datetime, uuid.UUID, str | None]] = []
    for root_id, versions in families.items():
        first = by_id[root_id]
        newest = max(v.created_at for v in versions)
        if kind in KINDS and first.mode != kind:
            continue
        if start is not None and newest < start:
            continue
        snippet = None
        if terms:
            family_prompts = [p for v in versions for p in prompts.get(v.id, [])]
            if not matches(terms, *(v.title for v in versions), *family_prompts):
                continue
            snippet = _snippet(terms, family_prompts)
        if score in SCORES:
            if first.status != "submitted":
                continue
            summary = quiz_summary(db, first)
            if _score_band(summary["earned_points"], summary["max_points"]) != score:
                continue
        kept.append((newest, root_id, snippet))

    kept.sort(key=lambda k: (k[0], str(k[1])), reverse=True)
    page = kept[offset : offset + limit]
    items = [quiz_summary(db, v) for _, root_id, _ in page for v in families[root_id]]
    return {
        "items": items,
        "matches": {str(root_id): snippet for _, root_id, snippet in page if snippet},
        "total": len(kept),
        "offset": offset,
        "limit": limit,
    }


# ---------------------------------------------------------------- answers

GRADE_FILTERS = ("waiting", "low", "0", "1", "2", "3", "4")


def answers(
    db: Session,
    user: User,
    now: datetime,
    *,
    course_id: uuid.UUID | None,
    q: str | None,
    grade: str | None,
    when: str | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    """Answers, newest change first (a grade given today stands before an answer written today). The search looks in
    the question and in the learner's answer; Grade is the answer's current grade ("low" = Fragile or lower)."""
    last_graded = select(func.max(Assessment.created_at)).where(Assessment.attempt_id == Attempt.id).scalar_subquery()
    latest = func.greatest(Attempt.submitted_at, func.coalesce(last_graded, Attempt.submitted_at))
    stmt = (
        select(Attempt.id, Attempt.kind, Attempt.answer_text, Question.prompt)
        .join(Question, Question.id == Attempt.question_id)
        .join(Course, Course.id == Question.course_id)
        .where(Attempt.user_id == user.id, Course.deleted_at.is_(None), Attempt.status != "replaced")
        .order_by(latest.desc(), Attempt.id)
    )
    if course_id is not None:
        stmt = stmt.where(Question.course_id == course_id)
    start = since(when, now)
    if start is not None:
        stmt = stmt.where(latest >= start)
    rows = db.execute(stmt).all()

    terms = words(q)
    if terms:
        rows = [r for r in rows if matches(terms, r.prompt, r.answer_text)]
    if grade in GRADE_FILTERS:
        graded: dict[uuid.UUID, list[Assessment]] = {}
        ids = [r.id for r in rows]
        for i in range(0, len(ids), 1000):
            for a in db.scalars(select(Assessment).where(Assessment.attempt_id.in_(ids[i : i + 1000]))):
                graded.setdefault(a.attempt_id, []).append(a)

        def keep(r: Any) -> bool:
            eff = effective_assessment(graded.get(r.id, []))
            if grade == "waiting":
                return eff is None and r.kind == "answer"
            if eff is None or eff.grade is None:
                return False
            return eff.grade <= 1 if grade == "low" else eff.grade == int(grade)

        rows = [r for r in rows if keep(r)]

    page_ids = [r.id for r in rows[offset : offset + limit]]
    return {
        "items": attempt_rows(db, page_ids),
        "total": len(rows),
        "offset": offset,
        "limit": limit,
    }
