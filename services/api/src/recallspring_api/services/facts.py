"""Facts (ADR-015, 2026-11-29): things to learn by heart, checked without a model and scheduled by FSRS-6.

Every answer is saved as written before it is checked. A right or wrong answer is decided at once; a close answer and
a shown answer wait for the learner's decision. The day's first decided answer of a fact counts for its schedule;
the schedule columns of ``facts`` are rebuilt from the counted answers each time (``learning/facts.py``).
"""

from __future__ import annotations

import math
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..errors import ApiError, not_found
from ..learning import facts as policy
from ..learning.scheduler import exam_target
from ..models import Concept, Course, Fact, FactAnswer, SourceSection, StudyTarget, User
from . import sources as source_svc
from .events import audit, learning_event
from .ownership import course_alive

MAX_PER_CALL = 40
MAX_ACCEPTED = 10
SECONDS_PER_FACT = 12  # for "~3 min" on Review
RESTORE_DAYS = 30


def today_for(user: User, now: datetime) -> date:
    return now.astimezone(ZoneInfo(user.timezone)).date()


def owned_fact(db: Session, user_id: uuid.UUID, fact_id: uuid.UUID, *, deleted: bool = False) -> Fact:
    fact = db.scalar(select(Fact).where(Fact.id == fact_id, Fact.user_id == user_id))
    if fact is None or (fact.deleted_at is not None) != deleted or not course_alive(db, fact.course_id):
        raise not_found("Fact")
    return fact


def next_exam(
    db: Session, user_id: uuid.UUID, course_id: uuid.UUID, today: date
) -> tuple[StudyTarget, policy.Exam] | None:
    target = db.scalar(
        select(StudyTarget)
        .where(
            StudyTarget.user_id == user_id,
            StudyTarget.course_id == course_id,
            StudyTarget.deleted_at.is_(None),
            StudyTarget.status == "upcoming",
            StudyTarget.due_date > today,
        )
        .order_by(StudyTarget.due_date, StudyTarget.id)
        .limit(1)
    )
    if target is None:
        return None
    return target, policy.Exam(day=target.due_date, target=exam_target(target.goal, target.exam_retention))


def new_per_day(course: Course, today: date) -> int | None:
    """Today's limit of new facts for the course; None = no limit (2026-11-30)."""
    if course.facts_new_per_day is None:
        return None
    if course.facts_boost_per_day and course.facts_boost_until and today <= course.facts_boost_until:
        return max(course.facts_new_per_day, course.facts_boost_per_day)
    return course.facts_new_per_day


# --------------------------------------------------------------------------- creating


def _clean(text: str, limit: int, what: str) -> str:
    value = re.sub(r"\s+", " ", text).strip()
    if not value:
        raise ApiError(422, "fact_empty", f"A fact needs a {what}.")
    if len(value) > limit:
        raise ApiError(422, "fact_too_long", f"A fact's {what} can be at most {limit} characters.")
    return value


def _accepted(values: list[str] | None, answer: str) -> list[str]:
    out: list[str] = []
    for v in values or []:
        v = _clean(v, 200, "accepted answer")
        if v != answer and v not in out:
            out.append(v)
    if len(out) > MAX_ACCEPTED:
        raise ApiError(422, "fact_too_many_accepted", f"A fact can list at most {MAX_ACCEPTED} other accepted answers.")
    return out


def _key(prompt: str) -> str:
    return " ".join(policy._parts(prompt))  # noqa: SLF001 - the checker's own normalisation


def create(
    db: Session,
    user: User,
    course: Course,
    items: list[dict[str, Any]],
    provenance: dict[str, Any],
    request_id: str | None,
) -> dict[str, Any]:
    """Facts from the assistant or the learner. A fact whose question the course already has is skipped."""
    if not items:
        raise ApiError(422, "facts_empty", "Send at least one fact.")
    now = clock.now()
    if len(items) > MAX_PER_CALL:
        raise ApiError(422, "facts_too_many", f"Send at most {MAX_PER_CALL} facts at a time.")
    existing = {
        _key(p)
        for p in db.scalars(
            select(Fact.prompt).where(Fact.course_id == course.id, Fact.user_id == user.id, Fact.deleted_at.is_(None))
        )
    }
    created: list[Fact] = []
    skipped: list[str] = []

    def add(prompt: str, answer: str, accepted: list[str] | None, item: dict[str, Any]) -> Fact | None:
        prompt = _clean(prompt, 500, "question")
        answer = _clean(answer, 200, "answer")
        if _key(prompt) in existing:
            skipped.append(prompt)
            return None
        existing.add(_key(prompt))
        fact = Fact(
            created_at=now + timedelta(microseconds=len(created)),  # a batch keeps the order it was sent in
            user_id=user.id,
            course_id=course.id,
            concept_id=item.get("concept_id"),
            group_name=_clean(item["group"], 80, "group") if item.get("group") else None,
            prompt=prompt,
            answer=answer,
            accepted=_accepted(accepted, answer),
            source_refs=[str(r) for r in item.get("source_refs") or []],
            provenance=provenance,
        )
        db.add(fact)
        created.append(fact)
        return fact

    for item in items:
        concept_id = item.get("concept_id")
        if concept_id is not None:
            concept = db.get(Concept, concept_id)
            if concept is None or concept.user_id != user.id or concept.course_id != course.id or concept.deleted_at:
                raise ApiError(422, "unknown_concept", "A fact's concept must be a concept of this course.")
        source_svc.sections_in_course(db, user.id, course.id, source_svc.parse_refs(item.get("source_refs") or []))
        forward = add(item["prompt"], item["answer"], item.get("accepted"), item)
        reverse = item.get("reverse")
        if reverse:
            back = add(reverse["prompt"], reverse["answer"], reverse.get("accepted"), item)
            if forward is not None and back is not None:
                db.flush()
                forward.pair_id, back.pair_id = back.id, forward.id
    db.flush()
    if created:  # one History line per call; each fact keeps its provenance
        learning_event(
            db,
            user_id=user.id,
            entity_type="course",
            entity_id=course.id,
            event_type="facts.created",
            payload={"count": len(created), "skipped": len(skipped), "origin": provenance.get("origin")},
            request_id=request_id,
        )
    return {"created": [view(f) for f in created], "skipped": skipped}


# --------------------------------------------------------------------------- reading


def _labels(db: Session, facts: list[Fact]) -> dict[str, str]:
    ids = {uuid.UUID(r) for f in facts for r in f.source_refs if _is_uuid(r)}
    if not ids:
        return {}
    rows = db.execute(select(SourceSection.id, SourceSection.citation_label).where(SourceSection.id.in_(ids)))
    return {str(i): label for i, label in rows}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _reviews(db: Session, fact_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[policy.FactReview]]:
    out: dict[uuid.UUID, list[policy.FactReview]] = {}
    if not fact_ids:
        return out
    rows = db.execute(
        select(FactAnswer.fact_id, FactAnswer.local_date, FactAnswer.passed)
        .where(FactAnswer.fact_id.in_(fact_ids), FactAnswer.counted.is_(True))
        .order_by(FactAnswer.local_date)
    )
    for fid, day, passed in rows:
        out.setdefault(fid, []).append(policy.FactReview(day=day, passed=bool(passed)))
    return out


def _schedule(fact: Fact) -> policy.FactSchedule:
    return policy.FactSchedule(
        state=fact.state,  # type: ignore[arg-type]
        due=fact.due_on,
        stability=fact.stability,
        difficulty=fact.difficulty,
        last_day=fact.last_review_on,
        reviews=fact.reviews,
        lapses=fact.lapses,
    )


def due_of(
    fact: Fact, reviews: list[policy.FactReview], exam: policy.Exam | None, today: date
) -> tuple[date | None, str]:
    return policy.due_with_exam(_schedule(fact), reviews, exam, today)


def status(fact: Fact, due: date | None, today: date) -> str:
    if fact.state == "new":
        return "new"
    if due is not None and due <= today:
        return "due"
    return fact.state


def view(
    fact: Fact,
    *,
    due: date | None = None,
    reason: str | None = None,
    today: date | None = None,
    labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "id": str(fact.id),
        "course_id": str(fact.course_id),
        "concept_id": str(fact.concept_id) if fact.concept_id else None,
        "group": fact.group_name,
        "prompt": fact.prompt,
        "answer": fact.answer,
        "accepted": list(fact.accepted),
        "pair_id": str(fact.pair_id) if fact.pair_id else None,
        "source_refs": list(fact.source_refs),
        "sources": [labels[r] for r in fact.source_refs if labels and r in labels],
        "created_by": {"learner": "learner", "anki": "anki"}.get(fact.provenance.get("origin") or "", "assistant"),
        "state": fact.state,
        "status": status(fact, due if due is not None else fact.due_on, today) if today else fact.state,
        "due_on": (due or fact.due_on).isoformat() if (due or fact.due_on) else None,
        "due_reason": reason,
        "last_review_on": fact.last_review_on.isoformat() if fact.last_review_on else None,
        "deleted_at": fact.deleted_at.isoformat() if fact.deleted_at else None,
    }


def _alive(db: Session, user: User, course_id: uuid.UUID) -> list[Fact]:
    return list(
        db.scalars(
            select(Fact)
            .where(Fact.user_id == user.id, Fact.course_id == course_id, Fact.deleted_at.is_(None))
            .order_by(Fact.created_at, Fact.id)
        )
    )


def _introduced_today(db: Session, user: User, course_id: uuid.UUID, today: date) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(Fact)
            .where(Fact.user_id == user.id, Fact.course_id == course_id, Fact.introduced_on == today)
        )
        or 0
    )


def _pick(
    db: Session,
    user: User,
    course: Course,
    facts: list[Fact],
    reviews: dict[uuid.UUID, list[policy.FactReview]],
    exam: policy.Exam | None,
    today: date,
) -> list[tuple[Fact, bool]]:
    """Today's facts in order, as (fact, new): those due (the most overdue first), then new ones up to today's limit,
    in the order they were added. Never both ways of a fact on one day."""
    answered_today = set(
        db.scalars(
            select(FactAnswer.fact_id).where(
                FactAnswer.user_id == user.id,
                FactAnswer.local_date == today,
                FactAnswer.counted.is_(True),
                FactAnswer.fact_id.in_([f.id for f in facts] or [uuid.uuid4()]),
            )
        )
    )
    blocked = {f.pair_id for f in facts if f.id in answered_today and f.pair_id}
    due_list: list[tuple[date, int, Fact]] = []
    for n, f in enumerate(facts):
        if f.state == "new" or f.id in answered_today:
            continue
        due, _ = due_of(f, reviews.get(f.id, []), exam, today)
        if due is not None and due <= today:
            due_list.append((due, n, f))
    chosen: list[tuple[Fact, bool]] = []
    for _, _, f in sorted(due_list, key=lambda x: (x[0], x[1])):
        if f.id in blocked:
            continue
        chosen.append((f, False))
        if f.pair_id:
            blocked.add(f.pair_id)
    limit = new_per_day(course, today)
    slots = None if limit is None else max(0, limit - _introduced_today(db, user, course.id, today))
    for f in facts:
        if slots is not None and slots <= 0:
            break
        if f.state != "new" or f.id in blocked:
            continue
        chosen.append((f, True))
        if slots is not None:
            slots -= 1
        if f.pair_id:
            blocked.add(f.pair_id)
    return chosen


def summary(db: Session, user: User, course: Course, now: datetime, facts: list[Fact] | None = None) -> dict[str, Any]:
    """Counts, what is due today, and whether the new-a-day pace is enough for the next exam."""
    today = today_for(user, now)
    facts = _alive(db, user, course.id) if facts is None else facts
    exam = next_exam(db, user.id, course.id, today)
    reviews = _reviews(db, [f.id for f in facts])
    chosen = _pick(db, user, course, facts, reviews, exam[1] if exam else None, today)
    due = sum(1 for _, new in chosen if not new)
    new_today = len(chosen) - due
    new_left = sum(1 for f in facts if f.state == "new")
    per_day = new_per_day(course, today)
    p = policy.pace(new_left, per_day, exam[1] if exam else None, today)
    return {
        "course_id": str(course.id),
        "total": len(facts),
        "recalled": sum(1 for f in facts if f.state == "recalled"),
        "learning": sum(1 for f in facts if f.state == "learning"),
        "new": new_left,
        "due": due,
        "new_today": new_today,
        "minutes": math.ceil(min(len(chosen), policy.ROUND_SIZE) * SECONDS_PER_FACT / 60),
        "pace": {
            "per_day": p.per_day,
            "base_per_day": course.facts_new_per_day,
            "boost_until": course.facts_boost_until.isoformat()
            if course.facts_boost_until and course.facts_boost_until >= today
            else None,
            "enough": p.enough,
            "suggested": p.suggested,
            "until": p.until.isoformat() if p.until else None,
            "exam": {"target_id": str(exam[0].id), "name": exam[0].name, "date": exam[0].due_date.isoformat()}
            if exam
            else None,
        },
    }


def course_facts(db: Session, user: User, course: Course, now: datetime) -> dict[str, Any]:
    today = today_for(user, now)
    facts = _alive(db, user, course.id)
    exam = next_exam(db, user.id, course.id, today)
    reviews = _reviews(db, [f.id for f in facts])
    labels = _labels(db, facts)
    items = []
    for f in facts:
        due, reason = due_of(f, reviews.get(f.id, []), exam[1] if exam else None, today)
        items.append(view(f, due=due, reason=reason, today=today, labels=labels))
    return {"summary": summary(db, user, course, now, facts), "items": items}


def due_overview(db: Session, user: User, now: datetime) -> dict[str, Any]:
    """Per course with facts: due today, new today and about how long (for Review)."""
    course_ids = list(
        db.scalars(
            select(Fact.course_id).where(Fact.user_id == user.id, Fact.deleted_at.is_(None)).group_by(Fact.course_id)
        )
    )
    out = []
    for cid in course_ids:
        course = db.get(Course, cid)
        if course is None or course.deleted_at is not None or course.status != "active":
            continue
        s = summary(db, user, course, now)
        if s["due"] or s["new_today"]:
            out.append({k: s[k] for k in ("course_id", "due", "new_today", "minutes")})
    return {"items": out}


def round_for(db: Session, user: User, course: Course, now: datetime) -> dict[str, Any]:
    """The facts to go through now: those due (the most overdue first), then new ones up to today's limit. Never both
    ways of a fact on one day."""
    today = today_for(user, now)
    facts = _alive(db, user, course.id)
    exam = next_exam(db, user.id, course.id, today)
    reviews = _reviews(db, [f.id for f in facts])
    labels = _labels(db, facts)
    chosen = _pick(db, user, course, facts, reviews, exam[1] if exam else None, today)
    chosen = chosen[: policy.ROUND_SIZE]
    return {
        "course_id": str(course.id),
        "items": [
            {
                "fact_id": str(f.id),
                "prompt": f.prompt,
                "new": new,
                # a new fact is shown first, with its answer; the others are asked from memory
                "answer": f.answer if new else None,
                "sources": [labels[r] for r in f.source_refs if r in labels],
                "numeric": bool(re.fullmatch(r"[\d\s.,:/-]+", f.answer)),
            }
            for f, new in chosen
        ],
        "summary": summary(db, user, course, now, facts),
    }


# --------------------------------------------------------------------------- answering


def refresh(db: Session, fact: Fact) -> None:
    """Rebuild the fact's schedule from its counted answers."""
    rows = db.execute(
        select(FactAnswer.answered_at, FactAnswer.local_date, FactAnswer.passed).where(
            FactAnswer.fact_id == fact.id, FactAnswer.counted.is_(True)
        )
    ).all()
    s = policy.replay(policy.first_per_day((at, day, bool(passed)) for at, day, passed in rows))
    fact.state = s.state
    fact.due_on = s.due
    fact.stability = s.stability
    fact.difficulty = s.difficulty
    fact.last_review_on = s.last_day
    fact.reviews = s.reviews
    fact.lapses = s.lapses
    fact.policy_version = policy.POLICY_VERSION


def _decide(db: Session, fact: Fact, ans: FactAnswer, passed: bool, now: datetime) -> None:
    ans.passed = passed
    ans.decided_at = now
    already = db.scalar(
        select(FactAnswer.id).where(
            FactAnswer.fact_id == fact.id,
            FactAnswer.local_date == ans.local_date,
            FactAnswer.counted.is_(True),
            FactAnswer.id != ans.id,
        )
    )
    ans.counted = already is None
    if ans.counted:
        db.flush()
        refresh(db, fact)


def _outcome(fact: Fact, ans: FactAnswer) -> dict[str, Any]:
    return {
        "answer_id": str(ans.id),
        "fact_id": str(fact.id),
        "mode": ans.mode,
        "result": ans.result,
        "written": ans.answer_text,
        "answer": fact.answer,
        "accepted": list(fact.accepted),
        "decided": ans.passed is not None,
        "passed": ans.passed,
        "counted": ans.counted,
        "next_due_on": fact.due_on.isoformat() if ans.counted and fact.due_on else None,
    }


def answer(
    db: Session,
    user: User,
    fact: Fact,
    *,
    client_request_id: uuid.UUID,
    mode: str,
    text: str,
    seconds: int | None,
    now: datetime,
) -> dict[str, Any]:
    """Save the answer as written, then check it. A typed answer that is right or wrong is decided now; a close or a
    shown one waits for :func:`decide`."""
    seen = db.scalar(
        select(FactAnswer).where(FactAnswer.user_id == user.id, FactAnswer.client_request_id == client_request_id)
    )
    if seen is not None:
        return _outcome(fact, seen)
    today = today_for(user, now)
    ans = FactAnswer(
        user_id=user.id,
        fact_id=fact.id,
        client_request_id=client_request_id,
        mode=mode,
        answer_text=text if mode in ("typed", "chat") else "",
        local_date=today,
        answer_seconds=seconds,
        check_version=policy.CHECK_VERSION,
        answered_at=now,
    )
    db.add(ans)
    db.flush()  # the answer as written is saved before it is checked
    if fact.introduced_on is None:
        fact.introduced_on = today
    if mode in ("typed", "chat"):  # a chat answer is checked as typed (migration 0063)
        ans.result = policy.check(text, [fact.answer, *fact.accepted])
        if ans.result in ("right", "wrong"):
            _decide(db, fact, ans, ans.result == "right", now)
    # No History line per answer: ``fact_answers`` keeps each one with its check version and the learner's decision.
    return _outcome(fact, ans)


def decide(db: Session, user: User, answer_id: uuid.UUID, decision: str, now: datetime) -> dict[str, Any]:
    """The learner's call on a close answer ("Count as right") or a shown one ("Knew it")."""
    ans = db.scalar(select(FactAnswer).where(FactAnswer.id == answer_id, FactAnswer.user_id == user.id))
    if ans is None:
        raise not_found("Answer")
    fact = owned_fact(db, user.id, ans.fact_id)
    if ans.passed is not None:
        if ans.decision == decision or (ans.decision is None and ans.passed == (decision == "right")):
            return _outcome(fact, ans)
        raise ApiError(409, "fact_answer_decided", "This answer is already decided.")
    if not (ans.mode == "shown" or ans.result == "close"):
        raise ApiError(409, "fact_answer_checked", "This answer was checked already.")
    ans.decision = decision
    _decide(db, fact, ans, decision == "right", now)
    return _outcome(fact, ans)


# --------------------------------------------------------------------------- changing


def update(db: Session, user: User, fact: Fact, changes: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    if "prompt" in changes and changes["prompt"] is not None:
        fact.prompt = _clean(changes["prompt"], 500, "question")
    if "answer" in changes and changes["answer"] is not None:
        fact.answer = _clean(changes["answer"], 200, "answer")
    if "accepted" in changes and changes["accepted"] is not None:
        fact.accepted = _accepted(changes["accepted"], fact.answer)
    if "group" in changes:
        fact.group_name = _clean(changes["group"], 80, "group") if changes["group"] else None
    audit(db, actor_id=user.id, action="fact.updated", target_type="fact", target_id=fact.id, request_id=request_id)
    return view(fact)


def remove(db: Session, user: User, fact: Fact, now: datetime, request_id: str | None) -> dict[str, Any]:
    """Soft delete (restorable). Its answers stay."""
    fact.deleted_at = now
    audit(db, actor_id=user.id, action="fact.deleted", target_type="fact", target_id=fact.id, request_id=request_id)
    return view(fact)


def restore(db: Session, user: User, fact: Fact, now: datetime, request_id: str | None) -> dict[str, Any]:
    if fact.deleted_at is not None and fact.deleted_at < now - timedelta(days=RESTORE_DAYS):
        raise ApiError(409, "restore_period_over", f"Removed facts can be restored for {RESTORE_DAYS} days.")
    fact.deleted_at = None
    audit(db, actor_id=user.id, action="fact.restored", target_type="fact", target_id=fact.id, request_id=request_id)
    return view(fact)


def set_pace(
    db: Session,
    user: User,
    course: Course,
    per_day: int | None,
    boost: int | None,
    until: date | None,
    now: datetime,
    *,
    no_limit: bool = False,
    set_boost: bool = True,
) -> None:
    """New facts a day (1-200, or no limit), and more until an exam (only when the learner accepts it). ``set_boost``
    false leaves an accepted exam boost as it is (the learner changed only their own number)."""
    today = today_for(user, now)
    if no_limit:
        course.facts_new_per_day = None
        set_boost, boost, until = True, None, None  # nothing to add on top of no limit
    elif per_day is not None:
        course.facts_new_per_day = per_day
    if set_boost and boost is None:
        course.facts_boost_per_day = None
        course.facts_boost_until = None
    elif set_boost:
        if course.facts_new_per_day is None:
            raise ApiError(409, "facts_no_limit", "This course has no limit on new facts a day.")
        if until is None or until < today:
            raise ApiError(422, "facts_pace_until", "Say until which day (today or later).")
        course.facts_boost_per_day = boost
        course.facts_boost_until = until
    audit(
        db,
        actor_id=user.id,
        action="facts.pace",
        target_type="course",
        target_id=course.id,
        details={
            "per_day": course.facts_new_per_day,
            "no_limit": course.facts_new_per_day is None,
            "boost": course.facts_boost_per_day,
            "until": course.facts_boost_until.isoformat() if course.facts_boost_until else None,
        },
    )
