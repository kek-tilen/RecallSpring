"""The terms of use of this server (ADR-016 §1, 2026-12-19), written by its operator and kept at ``RS_TERMS_URL``.

Without that address nothing is asked: one's own server needs no terms. With it, every new account accepts them, and
says it belongs to someone who is at least 16, whether it came with an invitation or by signing up. RecallSpring never
asks for a date of birth. Accounts that were there before are asked on Today and never locked out; the operator, whose
terms they are, is not. ``RS_TERMS_VERSION`` goes up when the terms change in a way people have to accept again.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..errors import ApiError
from ..models import User
from .events import audit
from .operators import is_operator

MIN_AGE = 16


def current() -> dict[str, Any] | None:
    """What a page shows next to the two boxes, or None where this server has no terms."""
    s = get_settings()
    return {"url": s.terms_url, "version": s.terms_version, "min_age": MIN_AGE} if s.terms_url else None


def check(adult: bool, version: int | None) -> int | None:
    """For a new account: both boxes ticked, for the terms as they are now. Returns the version to keep."""
    terms = current()
    if terms is None:
        return None
    if version is None or not adult:
        raise ApiError(
            422, "terms_needed", f"To make an account, say that you are at least {MIN_AGE} and accept the terms of use."
        )
    if version != terms["version"]:
        raise ApiError(409, "terms_changed", "The terms of use have just changed. Reload the page and read them again.")
    return version


def due(user: User) -> bool:
    terms = current()
    return terms is not None and not is_operator(user) and (user.terms_version or 0) < terms["version"]


def view(user: User) -> dict[str, Any]:
    """Settings › Account & system › Terms of use."""
    return {
        "terms": current(),
        "due": due(user),
        "accepted_version": user.terms_version,
        "accepted_at": user.terms_accepted_at.isoformat() if user.terms_accepted_at else None,
    }


def accept(db: Session, user: User, adult: bool, version: int | None, request_id: str | None) -> None:
    accepted = check(adult, version)
    if accepted is None or user.terms_version == accepted:
        return
    user.terms_version, user.terms_accepted_at = accepted, clock.now()
    audit(db, actor_id=user.id, action="terms.accepted", details={"version": accepted}, request_id=request_id)


def attention_item(user: User) -> dict[str, Any] | None:
    if not due(user):
        return None
    again = user.terms_version is not None
    return {
        "kind": "account",
        "id": "terms",
        "course_id": None,
        "title": "The terms of use changed" if again else "Read and accept the terms of use",
        "text": "You can go on studying. Read them and accept in Settings › Account & system › Terms of use.",
    }
