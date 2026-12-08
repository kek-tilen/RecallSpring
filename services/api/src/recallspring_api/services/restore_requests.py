"""Restore requests (2026-12-08): a learner asks the operator to bring something back from a backup.

The button only asks: encrypted backups open only with the operator's recovery key, so the operator restores by hand
(``recallspring restore-learner``, services/learner_restore.py), which marks the request done. The operator may mark
a request *In progress* or close it as *Not possible* with a note, in Settings › Server or with
``recallspring restore-requests close``. One open request per learner; the learner may withdraw it while it is
*Sent*. Closed requests are deleted 30 days after they closed. Never offered to an assistant.

The operator sees the learner's sign-in name and what they wrote, nothing else of theirs.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import String, cast, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import backup, clock
from ..db import new_session
from ..errors import ApiError
from ..models import RESTORE_OPEN, RestoreRequest, User
from .events import audit, learning_event
from .overview import restore_detail

KEEP_CLOSED_DAYS = 30
NOT_FOUND = "That restore request is not there any more."


def _clean(value: str | None, limit: int) -> str | None:
    text = " ".join((value or "").split()) if limit <= 200 else (value or "").strip()
    if len(text) > limit:
        raise ApiError(422, "validation_error", f"Keep it under {limit} characters.")
    return text or None


def view(row: RestoreRequest, username: str | None = None) -> dict[str, Any]:
    out = {
        "id": str(row.id),
        "scope": row.scope,
        "course_name": row.course_name,
        "when": row.when_text,
        "note": row.note,
        "deleted_on_purpose": row.deleted_on_purpose,
        "status": row.status,
        "operator_note": row.operator_note,
        "result": row.result or {},
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "closed_at": row.closed_at.isoformat() if row.closed_at else None,
        "result_text": restore_detail(row.result) if row.status == "done" and row.result else None,
        "command": command(row),
    }
    if username is not None:
        out["username"] = username
    return out


def command(row: RestoreRequest) -> str:
    """What the operator runs on the server (the recovery key on stdin)."""
    flag = " --include-deleted-on-purpose" if row.deleted_on_purpose else ""
    return f"recallspring restore-learner --request {str(row.id)[:8]}{flag} --identity -"


# ---------------------------------------------------------------- the learner


def mine(db: Session, user: User) -> dict[str, Any]:
    since = clock.now() - timedelta(days=KEEP_CLOSED_DAYS)
    rows = db.scalars(
        select(RestoreRequest)
        .where(
            RestoreRequest.user_id == user.id,
            RestoreRequest.dismissed_at.is_(None),
            RestoreRequest.status != "withdrawn",
            or_(RestoreRequest.closed_at.is_(None), RestoreRequest.closed_at >= since),
        )
        .order_by(RestoreRequest.created_at.desc())
    )
    items = [view(r) for r in rows]
    for item in items:
        item.pop("command")  # the operator's
    return {
        "items": items,
        "open": next((i for i in items if i["status"] in RESTORE_OPEN), None),
        "backup_days": backup.retention_days(),
    }


def create(
    db: Session,
    user: User,
    scope: str,
    course_name: str | None,
    when: str | None,
    note: str | None,
    deleted_on_purpose: bool,
    request_id: str | None,
) -> RestoreRequest:
    if scope not in ("course", "everything"):
        raise ApiError(422, "validation_error", "Choose one course or everything that is missing.")
    name = _clean(course_name, 200) if scope == "course" else None
    if scope == "course" and not name:
        raise ApiError(422, "course_name_missing", "Write the name of the course as you remember it.")
    if db.scalar(
        select(RestoreRequest.id).where(RestoreRequest.user_id == user.id, RestoreRequest.status.in_(RESTORE_OPEN))
    ):
        raise ApiError(409, "restore_request_open", "You already have a request waiting. Withdraw it to ask again.")
    row = RestoreRequest(
        user_id=user.id,
        scope=scope,
        course_name=name,
        when_text=_clean(when, 100),
        note=_clean(note, 500),
        deleted_on_purpose=deleted_on_purpose,
        status="sent",
        updated_at=clock.now(),
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:  # two requests at the same moment
        raise ApiError(409, "restore_request_open", "You already have a request waiting.") from exc
    audit(
        db,
        actor_id=user.id,
        action="restore.requested",
        target_type="restore_request",
        target_id=row.id,
        details={"scope": scope, "deleted_on_purpose": deleted_on_purpose},
        request_id=request_id,
    )
    return row


def _own(db: Session, user: User, request_id_: uuid.UUID) -> RestoreRequest:
    row = db.get(RestoreRequest, request_id_)
    if row is None or row.user_id != user.id:
        raise ApiError(404, "not_found", NOT_FOUND)
    return row


def withdraw(db: Session, user: User, request_id_: uuid.UUID, request_id: str | None) -> RestoreRequest:
    row = _own(db, user, request_id_)
    if row.status != "sent":
        raise ApiError(409, "restore_request_started", "The operator has started on it; it can no longer be withdrawn.")
    now = clock.now()
    row.status, row.closed_at, row.updated_at = "withdrawn", now, now
    audit(
        db,
        actor_id=user.id,
        action="restore.withdrawn",
        target_type="restore_request",
        target_id=row.id,
        request_id=request_id,
    )
    return row


def dismiss(db: Session, user: User, request_id_: uuid.UUID) -> RestoreRequest:
    row = _own(db, user, request_id_)
    if row.status in RESTORE_OPEN:
        raise ApiError(409, "restore_request_open", "Withdraw a request that is still waiting.")
    row.dismissed_at = clock.now()
    return row


# ---------------------------------------------------------------- the operator


def for_operator(db: Session) -> dict[str, Any]:
    since = clock.now() - timedelta(days=KEEP_CLOSED_DAYS)
    rows = db.execute(
        select(RestoreRequest, User.username)
        .join(User, User.id == RestoreRequest.user_id)
        .where(or_(RestoreRequest.closed_at.is_(None), RestoreRequest.closed_at >= since))
        .order_by(RestoreRequest.closed_at.is_not(None), RestoreRequest.created_at.desc())
    ).all()
    items = [view(r, username) for r, username in rows]
    return {"items": items, "waiting": sum(1 for i in items if i["status"] in RESTORE_OPEN)}


def find(db: Session, short_or_full: str) -> RestoreRequest:
    """A request by its id or the first 8 characters of it (as the command shows it)."""
    value = short_or_full.strip().lower()
    try:
        row = db.get(RestoreRequest, uuid.UUID(value))
    except ValueError:
        if len(value) < 8:
            raise ApiError(404, "not_found", NOT_FOUND) from None
        matches = list(
            db.scalars(select(RestoreRequest).where(cast(RestoreRequest.id, String).like(f"{value}%")).limit(2))
        )
        row = matches[0] if len(matches) == 1 else None
    if row is None:
        raise ApiError(404, "not_found", NOT_FOUND)
    return row


def _open(db: Session, request_id_: uuid.UUID) -> RestoreRequest:
    row = db.get(RestoreRequest, request_id_, with_for_update=True)
    if row is None:
        raise ApiError(404, "not_found", NOT_FOUND)
    if row.status not in RESTORE_OPEN:
        raise ApiError(409, "restore_request_closed", "This request is already closed.")
    return row


def start(db: Session, operator: User, request_id_: uuid.UUID, request_id: str | None) -> RestoreRequest:
    row = _open(db, request_id_)
    row.status, row.updated_at = "in_progress", clock.now()
    audit(
        db,
        actor_id=operator.id,
        action="restore.in_progress",
        target_type="restore_request",
        target_id=row.id,
        request_id=request_id,
    )
    return row


def not_possible(
    db: Session, operator: User | None, request_id_: uuid.UUID, note: str, request_id: str | None
) -> RestoreRequest:
    text = _clean(note, 500)
    if not text:
        raise ApiError(422, "operator_note_missing", "Tell the learner why, in a sentence.")
    row = _open(db, request_id_)
    now = clock.now()
    row.status, row.operator_note, row.closed_at, row.updated_at = "not_possible", text, now, now
    audit(
        db,
        actor_id=operator.id if operator else None,
        action="restore.not_possible",
        target_type="restore_request",
        target_id=row.id,
        request_id=request_id,
    )
    return row


def done(db: Session, request_id_: uuid.UUID, result: dict[str, Any]) -> RestoreRequest:
    """Called by the restore command after ``--apply``: the learner sees what came back, in Settings and History."""
    row = _open(db, request_id_)
    now = clock.now()
    row.status, row.result, row.closed_at, row.updated_at = "done", result, now, now
    audit(
        db,
        actor_id=None,
        action="restore.done",
        target_type="restore_request",
        target_id=row.id,
        details={k: v for k, v in result.items() if k != "course_title"},
    )
    learning_event(
        db,
        user_id=row.user_id,
        entity_type="restore_request",
        entity_id=row.id,
        event_type="restore.done",
        payload=result,
        request_id=None,
    )
    return row


def expire_closed() -> int:
    """Worker: closed requests (and what the learner wrote in them) go 30 days after they closed."""
    with new_session() as db:
        cutoff = clock.now() - timedelta(days=KEEP_CLOSED_DAYS)
        n = db.execute(
            delete(RestoreRequest).where(RestoreRequest.closed_at.is_not(None), RestoreRequest.closed_at < cutoff)
        ).rowcount
        db.commit()
    return int(n or 0)
