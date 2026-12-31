"""Contact details for Cloud invitations, visible only in the operator's inbox."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..errors import ApiError
from ..models import InvitationRequest
from . import mail, removed

KEEP_DAYS = 60
MAX_PENDING = 2000
INBOX_LOCK = 6172583


def require_cloud() -> None:
    if get_settings().deployment != "cloud":
        raise ApiError(404, "not_found", "This server does not take requests for invitations.")


def cutoff(now: datetime) -> datetime:
    return now - timedelta(days=KEEP_DAYS)


def submit(db: Session, email: str) -> None:
    email = mail.check_address(email)

    now = clock.now()
    # Serialize the capacity check so parallel public submissions cannot grow the inbox past the limit.
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": INBOX_LOCK})
    expire(db, now)
    if db.scalar(select(func.count()).select_from(InvitationRequest)) >= MAX_PENDING:
        raise ApiError(503, "invitation_inbox_full", "The invitation list is full. Please try again later.")
    db.execute(insert(InvitationRequest).values(id=uuid.uuid4(), email=email, created_at=now).on_conflict_do_nothing())


def take(db: Session, request_id: uuid.UUID) -> str | None:
    """Remove a request and return its address; None when it is not there. On the removed-for-good list, so a restore
    from an older backup does not bring the address back (2026-12-31)."""
    email = db.scalar(
        delete(InvitationRequest).where(InvitationRequest.id == request_id).returning(InvitationRequest.email)
    )
    if email is not None:
        removed.record("delete_now", InvitationRequest.__tablename__, [(request_id, None)])
    return email


def expire(db: Session, now: datetime) -> None:
    db.execute(delete(InvitationRequest).where(InvitationRequest.created_at <= cutoff(now)))
