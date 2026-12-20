"""Export: everything of one learner as plain files (BYOS step 1, 2026-11-27; complete since 2026-12-20).

The worker builds a ZIP under ``storage_dir/exports/<user id>/<export id>.zip`` (no model calls):

    RecallSpring export <date>/
      README.txt                              (what is where, and what is not here and why)
      <course>/material/<folders>/<file as uploaded>
      <course>/notes/<date> <title>.md        (exactly as saved; earlier versions in their own folder)
      <course>/cheat sheets/<exam>.md, explanations.md
      <course>/concepts.csv, exams.csv, answers.csv, facts.csv, fact answers.csv, study sessions.csv
      <course>/simulations/<date> <title>.md
      chats/<folders>/<date> <title>.md
      focus.csv, history.csv, account/
      answers.json                            (every answer with its question, sources and all assessments)
      data/<table>.json, data/manifest.json   (the same records with their ids; services/export_data.py)
      Recently deleted/                       (only when the learner asks for it)

``export_build.py`` makes it in the worker, ``export_pages.py`` writes the pages for people.

The learner chooses everything (the default), some courses, or some parts. History and the account go only into an
export of everything. Never in it: another learner's records, passwords, keys, tokens, and the answer key of a
question the learner has not answered. Making and downloading one needs the password or a passkey again
(``api/exports.py``), because the ZIP has everything in one place and is not encrypted; the learner is told by e-mail.
The ZIP is deleted 24 hours after it is ready. One export at a time per learner.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import AiConversation, Attempt, AuditEvent, Course, Export, Note, Question, Source, User
from . import addresses, deleted
from .events import audit
from .export_data import ACCOUNT, ALL_PARTS, MATERIAL

log = logging.getLogger("recallspring.export")

MAKE_EXPORT = "make_export"
KEEP_FOR = timedelta(hours=24)
ACTIVE = ("queued", "running")
TELL_AT_MOST = 3  # messages about exports in 24 hours


# ---------------------------------------------------------------- what can be exported


def _courses(db: Session, user: User, course_ids: list[uuid.UUID] | None = None) -> list[Course]:
    query = select(Course).where(Course.user_id == user.id, Course.deleted_at.is_(None))
    if course_ids is not None:
        query = query.where(Course.id.in_(course_ids))
    return list(db.scalars(query.order_by(Course.title)))


def estimate(db: Session, user: User) -> list[dict[str, Any]]:
    """Per course: how many files and bytes of material, notes and answers an export would hold."""
    courses = _courses(db, user)
    ids = [c.id for c in courses]
    if not ids:
        return []
    files = dict(
        (cid, (n, b))
        for cid, n, b in db.execute(
            select(Source.course_id, func.count(), func.coalesce(func.sum(Source.byte_size), 0))
            .where(Source.user_id == user.id, Source.course_id.in_(ids), Source.deleted_at.is_(None))
            .group_by(Source.course_id)
        )
    )
    notes = dict(
        db.execute(
            select(Note.course_id, func.count())
            .where(Note.user_id == user.id, Note.course_id.in_(ids), Note.deleted_at.is_(None))
            .group_by(Note.course_id)
        ).all()
    )
    answers = dict(
        db.execute(
            select(Question.course_id, func.count())
            .join(Attempt, Attempt.question_id == Question.id)
            .where(Attempt.user_id == user.id, Question.course_id.in_(ids))
            .group_by(Question.course_id)
        ).all()
    )
    return [
        {
            "id": str(c.id),
            "title": c.title,
            "files": int(files.get(c.id, (0, 0))[0]),
            "bytes": int(files.get(c.id, (0, 0))[1]),
            "notes": int(notes.get(c.id, 0)),
            "answers": int(answers.get(c.id, 0)),
        }
        for c in courses
    ]


def waiting(db: Session, user: User) -> dict[str, int]:
    """What Recently deleted would add: items in its list, and the bytes of their files."""
    gone = select(Course.id).where(Course.user_id == user.id, Course.deleted_at.is_not(None))
    size = db.scalar(
        select(func.coalesce(func.sum(Source.byte_size), 0)).where(
            Source.user_id == user.id, or_(Source.deleted_at.is_not(None), Source.course_id.in_(gone))
        )
    )
    return {"items": len(deleted.recently_deleted(db, user)["items"]), "bytes": int(size or 0)}


def _chats(db: Session, user: User) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(AiConversation)
            .where(AiConversation.user_id == user.id, AiConversation.deleted_at.is_(None))
        )
        or 0
    )


# ---------------------------------------------------------------- rows and views


def folder(user_id: uuid.UUID) -> Path:
    return get_settings().storage_dir / "exports" / str(user_id)


def zip_path(row: Export) -> Path:
    return folder(row.user_id) / f"{row.id}.zip"


def file_name(row: Export) -> str:
    return f"RecallSpring export {row.created_at:%Y-%m-%d}.zip"


def item(row: Export) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "state": row.state,
        "destination": row.destination,
        "options": row.options,
        "progress": row.progress or None,
        "counts": row.counts or None,
        "byte_size": row.byte_size,
        "file_name": file_name(row) if row.created_at else None,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "downloaded_at": row.downloaded_at.isoformat() if row.downloaded_at else None,
    }


def _latest(db: Session, user: User) -> Export | None:
    return db.scalar(select(Export).where(Export.user_id == user.id).order_by(Export.created_at.desc()).limit(1))


def view(db: Session, user: User) -> dict[str, Any]:
    latest = _latest(db, user)
    last_ready = db.scalar(
        select(func.max(Export.finished_at)).where(Export.user_id == user.id, Export.state.in_(("ready", "expired")))
    )
    return {
        "courses": estimate(db, user),
        "chats": _chats(db, user),
        "recently_deleted": waiting(db, user),
        "current": item(latest) if latest else None,
        "last_export_at": last_ready.isoformat() if last_ready else None,
        "keep_hours": int(KEEP_FOR.total_seconds() // 3600),
        "drive": _drive_ready(db, user),
    }


def _drive_ready(db: Session, user: User) -> bool:
    """Whether "To my Drive" is offered: the learner's Drive is connected and they chose "Exports go here too".
    A suspended learner only downloads."""
    from . import my_drive

    conn = my_drive.connection(db, user.id)
    return not user.suspended and conn is not None and conn.exports and conn.state != "revoked"


def owned(db: Session, user: User, export_id: uuid.UUID) -> Export:
    row = db.get(Export, export_id)
    if row is None or row.user_id != user.id:
        raise ApiError(404, "not_found", "That export is not there any more.")
    return row


# ---------------------------------------------------------------- asking for one


def create(
    db: Session,
    user: User,
    *,
    course_ids: list[uuid.UUID] | None,
    parts: list[str],
    with_deleted: bool,
    destination: str,
    request_id: str | None,
) -> Export:
    from ..ingest.jobs import enqueue

    if not parts:
        raise ApiError(422, "nothing_to_export", "Choose at least one part.")
    if course_ids is not None and set(parts) <= {ACCOUNT}:
        raise ApiError(422, "nothing_to_export", "Your account goes only into an export of everything.")
    busy = db.scalar(select(Export.id).where(Export.user_id == user.id, Export.state.in_(ACTIVE)))
    if busy:
        raise ApiError(409, "export_running", "An export is already being made. Wait for it or stop it.")
    if destination == "drive" and not _drive_ready(db, user):
        raise ApiError(409, "drive_not_connected", "Connect your cloud folder and turn on Exports go here too first.")
    courses = _courses(db, user, course_ids)
    if course_ids is not None and len(courses) != len(set(course_ids)):
        raise ApiError(404, "not_found", "One of those courses is not there any more.")
    if course_ids is not None and not courses:
        raise ApiError(422, "nothing_to_export", "Choose at least one course.")
    chosen = {str(c.id) for c in courses}
    need = sum(c["bytes"] for c in estimate(db, user) if c["id"] in chosen) if MATERIAL in parts else 0
    if with_deleted and MATERIAL in parts:
        need += waiting(db, user)["bytes"]
    target = folder(user.id)
    target.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target).free < need + get_settings().min_free_disk_bytes:
        raise ApiError(507, "not_enough_space", "Not enough free disk space on the server for this export.")
    asked = {p: p in parts for p in ALL_PARTS} | {"deleted": with_deleted}
    row = Export(
        user_id=user.id,
        state="queued",
        options={"course_ids": [str(c.id) for c in courses] if course_ids is not None else None, **asked},
        destination=destination,
    )
    db.add(row)
    db.flush()
    enqueue(db, user_id=user.id, type=MAKE_EXPORT, payload={"export_id": str(row.id)})
    _tell(db, user)
    audit(
        db,
        actor_id=user.id,
        action="export.created",
        target_type="export",
        target_id=row.id,
        details={"courses": len(courses), **asked, "destination": destination},
        request_id=request_id,
    )
    return row


def _tell(db: Session, user: User) -> None:
    """By e-mail: somebody who got into the account must not be able to take everything quietly. A few a day are
    enough to notice, and making exports over and over must not use up the server's messages."""
    today = clock.now() - timedelta(days=1)
    made = db.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.actor_id == user.id, AuditEvent.action == "export.created", AuditEvent.occurred_at > today)
    )
    if (made or 0) < TELL_AT_MOST:
        addresses.tell(db, user, "export_made_suspended" if user.suspended else "export_made")


def cancel(db: Session, user: User, export_id: uuid.UUID) -> Export:
    row = owned(db, user, export_id)
    if row.state in ACTIVE:
        row.state = "cancelled"
        row.finished_at = clock.now()
    elif row.state == "ready":  # removing a finished one deletes its file at once
        remove_file(row)
        row.state, row.expires_at = "expired", clock.now()
    return row


def remove_file(row: Export) -> None:
    for p in (zip_path(row), zip_path(row).with_suffix(".part")):
        try:
            p.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - locked on Windows; the next sweep retries
            log.warning("could not remove export %s", row.id)


# ---------------------------------------------------------------- after


def mark_downloaded(db: Session, user: User, row: Export, request_id: str | None) -> Path:
    if row.state != "ready" or not zip_path(row).exists():
        raise ApiError(410, "export_gone", "This export is no longer kept. Make a new one.")
    row.downloaded_at = clock.now()
    audit(
        db,
        actor_id=user.id,
        action="export.downloaded",
        target_type="export",
        target_id=row.id,
        details={"bytes": row.byte_size},
        request_id=request_id,
    )
    return zip_path(row)


def expire_all() -> int:
    """Delete finished exports past their 24 hours, and leftovers of stopped or failed ones. Never raises."""
    removed = 0
    try:
        with new_session() as db:
            now = clock.now()
            for row in db.scalars(select(Export).where(Export.state == "ready", Export.expires_at <= now)):
                remove_file(row)
                row.state = "expired"
                removed += 1
            db.commit()
    except Exception:  # noqa: BLE001 - the worker must keep running
        log.exception("export sweep failed")
    return removed


def attention_item(db: Session, user: User) -> dict[str, Any] | None:
    """Today › Needs attention: a finished export waiting to be downloaded, or one that failed."""
    row = _latest(db, user)
    if row is None:
        return None
    base = {"kind": "export", "id": str(row.id), "course_id": None}
    if row.destination == "drive" and row.state == "ready" and row.error and row.downloaded_at is None:
        from ..cloud import LABELS
        from ..models import DriveConnection

        conn = db.get(DriveConnection, user.id)
        return base | {
            "title": f"Your export could not go to {LABELS.get(conn.provider if conn else 'google', 'the cloud')}",
            "text": "Download it in Settings → Data & backups → Export instead; it is kept for 24 hours.",
        }
    if row.destination != "download":
        return None
    if row.state == "ready" and row.downloaded_at is None and row.expires_at and row.expires_at > clock.now():
        return base | {
            "title": "Your export is ready",
            "text": "Download it in Settings → Data & backups → Export; it is kept for 24 hours.",
        }
    if row.state == "failed" and row.finished_at and clock.now() - row.finished_at < KEEP_FOR:
        return base | {"title": "Export failed", "text": "Try again in Settings → Data & backups → Export."}
    return None
