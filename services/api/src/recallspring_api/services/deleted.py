"""Everything the learner deleted in the last 30 days, in one list (Settings › Data & backups › Recently deleted).

Read-only: restoring uses each item's own endpoint, removing for good is services/purge.py (Delete now). Items of a
deleted course are not listed on their own; they come back with the course (they carry its ``deleted_at`` stamp) and
the course line says what it brings back. A recording's transcript comes back with the recording. Explanation versions
stay with their explanation. Files and courses say how much space they hold (ADR-016 §3).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import clock
from ..models import AiConversation, Course, Fact, FocusSession, Note, Source, StudyTarget, User
from . import removed

RESTORE_DAYS = 30


def _item(
    kind: str, id_: uuid.UUID, title: str, deleted_at: datetime, course: str | None, **extra: Any
) -> dict[str, Any]:
    return {
        "type": kind,
        "id": str(id_),
        "title": title,
        "course_title": course,
        "deleted_at": deleted_at.isoformat(),
        "restorable_until": (deleted_at + timedelta(days=RESTORE_DAYS)).isoformat(),
        **extra,
    }


def recently_deleted(db: Session, user: User) -> dict[str, Any]:
    since = clock.now() - timedelta(days=RESTORE_DAYS)
    gone = set(db.scalars(select(Course.id).where(Course.user_id == user.id, Course.deleted_at.is_not(None))))
    titles = {cid: name for cid, name in db.execute(select(Course.id, Course.title).where(Course.user_id == user.id))}
    items: list[dict[str, Any]] = []

    def brought(model: Any, course: Course) -> int:
        stmt = (
            select(func.count())
            .select_from(model)
            .where(model.course_id == course.id, model.deleted_at == course.deleted_at)
        )
        return db.scalar(stmt) or 0

    for c in db.scalars(
        select(Course).where(Course.user_id == user.id, Course.deleted_at.is_not(None), Course.deleted_at >= since)
    ):
        with_ = {"notes": brought(Note, c), "exams": brought(StudyTarget, c), "materials": brought(Source, c)}
        assert c.deleted_at is not None
        items.append(_item("course", c.id, c.title, c.deleted_at, None, color=c.color, brings=with_))

    def recent(model: Any) -> list[Any]:
        stmt = select(model).where(model.user_id == user.id, model.deleted_at.is_not(None), model.deleted_at >= since)
        return [r for r in db.scalars(stmt) if r.course_id not in gone]

    for t in recent(StudyTarget):
        due = t.due_date.isoformat()
        items.append(_item("exam", t.id, t.name, t.deleted_at, titles.get(t.course_id), due_date=due))
    for n in recent(Note):
        items.append(_item("note", n.id, n.title, n.deleted_at, titles.get(n.course_id)))
    for f in recent(FocusSession):
        extra = {"started_at": f.started_at.isoformat(), "ended_at": f.ended_at.isoformat()}
        items.append(_item("focus", f.id, "Focus block", f.deleted_at, titles.get(f.course_id), **extra))
    for fact in recent(Fact):
        items.append(
            _item("fact", fact.id, fact.prompt, fact.deleted_at, titles.get(fact.course_id), answer=fact.answer)
        )
    for a in recent(AiConversation):
        items.append(_item("chat", a.id, a.title, a.deleted_at, titles.get(a.course_id)))
    files = recent(Source)
    transcripts = {(f.transcript_source_id, f.deleted_at) for f in files if f.transcript_source_id}
    for f in files:
        if (f.id, f.deleted_at) in transcripts:
            continue  # comes back (and goes) with its recording
        items.append(_item("file", f.id, f.filename, f.deleted_at, titles.get(f.course_id), file_kind=f.kind))
    for i in items:
        if i["type"] in ("file", "course"):
            i["bytes"] = freed_bytes(db, user, [(i["type"], uuid.UUID(i["id"]))])

    items.sort(key=lambda i: i["deleted_at"], reverse=True)
    return {
        "restorable_days": RESTORE_DAYS,
        "items": items,
        "bytes": freed_bytes(db, user, [(i["type"], uuid.UUID(i["id"])) for i in items]),
        "backup_days": removed.copies_days(),
    }


def freed_bytes(db: Session, user: User, chosen: list[tuple[str, uuid.UUID]]) -> int:
    """The stored originals that removing these items frees: only what no other file of the learner keeps."""
    ids = [i for k, i in chosen if k == "file"]
    courses = [i for k, i in chosen if k == "course"]
    if not ids and not courses:
        return 0
    transcripts = select(Source.transcript_source_id).where(
        Source.id.in_(ids), Source.transcript_source_id.is_not(None)
    )
    picked = or_(Source.id.in_(ids), Source.id.in_(transcripts), Source.course_id.in_(courses))
    going = select(Source.storage_key).where(Source.user_id == user.id, picked)
    staying = select(Source.storage_key).where(Source.user_id == user.id, ~picked)
    sizes = db.execute(
        select(Source.storage_key, func.max(Source.byte_size))
        .where(Source.user_id == user.id, Source.storage_key.in_(going), Source.storage_key.not_in(staying))
        .group_by(Source.storage_key)
    ).all()
    return sum(int(size or 0) for _, size in sizes)
