"""A message from the operator to everybody on this server (2026-12-19): after an outage, before planned work, or before
the server closes. Written in Settings › Server, shown on Today until each learner closes it or its days are over.

One at a time: a new one takes the place of the last, and taking it back removes it. Plain text, never Markdown or
HTML. It is not passed to assistants: it is for people, and text in a tool's answer could read like an instruction.
The audit says that a message was shown or taken back, not what it said.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .. import clock
from ..errors import ApiError
from ..models import ServerMessage, ServerMessageClose, User
from .events import audit

MAX_TITLE = 120
MAX_TEXT = 1000
MAX_DAYS = 30
_LOCK = 0x52534D47  # "RSMG": two messages sent at once wait for each other


def _row(db: Session) -> ServerMessage | None:
    return db.scalar(select(ServerMessage).limit(1))


def _shown(row: ServerMessage) -> dict[str, Any]:
    return {"id": str(row.id), "title": row.title, "text": row.text, "created_at": row.created_at.isoformat()}


def view(db: Session) -> dict[str, Any]:
    """Settings › Server › Message to learners."""
    row = _row(db)
    people = db.scalar(select(func.count(User.id)).where(User.deleted_at.is_(None), User.role != "operator"))
    out: dict[str, Any] = {"message": None, "learners": int(people or 0)}
    if row is not None:
        closed = db.scalar(
            select(func.count(ServerMessageClose.id))
            .join(User, User.id == ServerMessageClose.user_id)
            .where(ServerMessageClose.message_id == row.id, User.role != "operator", User.deleted_at.is_(None))
        )
        out["message"] = {
            **_shown(row),
            "until": row.shown_until.isoformat(),
            "ended": row.shown_until <= clock.now(),
            "closed_by": int(closed or 0),
        }
    return out


def show(db: Session, operator: User, title: str, text: str, days: int, request_id: str | None) -> None:
    title, text = " ".join(title.split()), text.strip()
    if not title or not text:
        raise ApiError(422, "message_empty", "Write a title and a message.")
    db.execute(select(func.pg_advisory_xact_lock(_LOCK)))
    db.execute(delete(ServerMessage))
    now = clock.now()
    row = ServerMessage(id=uuid.uuid4(), title=title, text=text, created_at=now, shown_until=now + timedelta(days=days))
    db.add(row)
    db.flush()
    audit(db, actor_id=operator.id, action="server_message.shown", details={"days": days}, request_id=request_id)


def take_back(db: Session, operator: User, request_id: str | None) -> None:
    if db.execute(delete(ServerMessage).returning(ServerMessage.id)).first() is not None:
        audit(db, actor_id=operator.id, action="server_message.taken_back", request_id=request_id)


def for_today(db: Session, user: User) -> dict[str, Any] | None:
    row = _row(db)
    if row is None or row.shown_until <= clock.now():
        return None
    closed = select(ServerMessageClose.id).where(
        ServerMessageClose.message_id == row.id, ServerMessageClose.user_id == user.id
    )
    return None if db.scalar(closed) is not None else _shown(row)


def close(db: Session, user: User, message_id: uuid.UUID) -> None:
    """Hide it for this learner. One that was taken back or replaced meanwhile needs nothing."""
    found = select(ServerMessage.id).where(ServerMessage.id == message_id).with_for_update(read=True)
    if db.scalar(found) is not None:
        values = {"id": uuid.uuid4(), "message_id": message_id, "user_id": user.id, "closed_at": clock.now()}
        db.execute(insert(ServerMessageClose).values(values).on_conflict_do_nothing())
