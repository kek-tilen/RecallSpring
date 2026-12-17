"""Contact details for Cloud invitations, visible only in the operator's inbox."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..errors import ApiError
from ..models import InvitationRequest

KEEP_DAYS = 60
MAX_PENDING = 2000
INBOX_LOCK = 6172583


def require_cloud() -> None:
    if get_settings().deployment != "cloud":
        raise ApiError(404, "not_found", "This server does not take requests for invitations.")


def cutoff(now: datetime) -> datetime:
    return now - timedelta(days=KEEP_DAYS)


def submit(db: Session, email: str) -> None:
    email = email.strip()
    if any(not 33 <= ord(char) <= 126 for char in email):
        raise ApiError(422, "email_invalid", "Enter a valid email address.")
    try:
        address = Address(addr_spec=email)
    except (HeaderParseError, ValueError):
        raise ApiError(422, "email_invalid", "Enter a valid email address.") from None
    if not address.username or "." not in address.domain:
        raise ApiError(422, "email_invalid", "Enter a valid email address.")

    now = clock.now()
    # Serialize the capacity check so parallel public submissions cannot grow the inbox past the limit.
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": INBOX_LOCK})
    expire(db, now)
    if db.scalar(select(func.count()).select_from(InvitationRequest)) >= MAX_PENDING:
        raise ApiError(503, "invitation_inbox_full", "The invitation list is full. Please try again later.")
    db.execute(
        insert(InvitationRequest)
        .values(id=uuid.uuid4(), email=email, created_at=now)
        .on_conflict_do_nothing()
    )


def expire(db: Session, now: datetime) -> None:
    db.execute(delete(InvitationRequest).where(InvitationRequest.created_at <= cutoff(now)))
