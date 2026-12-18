"""Telling a learner that somebody else can set, or did set, their password (ADR-016 §1 "Getting back in",
2026-12-18).

A sign-in link from the operator gives whoever opens it control of the account, so the learner sees it on Today and
in Settings › Sign-in: while the link waits they can cancel it, and once it was used they are told the password
changed. ``recallspring reset-password`` on the server and a link by e-mail (new_password.py) leave the same notice,
and so does an earlier address that was put back from a message. Closing a notice hides it there; History keeps the
event.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import clock
from ..errors import ApiError
from ..models import AccountNotice, SignInLink, User
from .events import audit

LINK = "sign_in_link"
COMMAND = "password_command"
BY_EMAIL = "password_by_email"
PUT_BACK = "address_put_back"
STATES = {COMMAND: "reset", BY_EMAIL: "emailed", PUT_BACK: "put_back"}  # without a link of their own

# How the operator says they checked that the request came from the learner: in the audit, and shown to the learner.
CHECKED = {
    "in_person": "in person",
    "known_channel": "through a contact they already had",
    "other": "another way",
}


def add(
    db: Session, user_id: uuid.UUID, kind: str, link_id: uuid.UUID | None = None, checked: str | None = None
) -> None:
    db.add(AccountNotice(user_id=user_id, kind=kind, link_id=link_id, checked=checked, created_at=clock.now()))


def link_used(db: Session, link_id: uuid.UUID) -> None:
    """The password changed: show the notice (again), also when the learner closed it while the link waited."""
    db.execute(update(AccountNotice).where(AccountNotice.link_id == link_id).values(closed_at=None))


def address_settled(db: Session, user_id: uuid.UUID) -> None:
    """The address was confirmed or changed from inside the account: nothing left to decide about it."""
    db.execute(
        update(AccountNotice)
        .where(AccountNotice.user_id == user_id, AccountNotice.kind == PUT_BACK, AccountNotice.closed_at.is_(None))
        .values(closed_at=clock.now())
    )


def open_notices(db: Session, user: User) -> list[dict[str, Any]]:
    """What the learner still has to see, newest first. A link that ended unused needs nothing from them."""
    rows = db.execute(
        select(AccountNotice, SignInLink)
        .outerjoin(SignInLink, SignInLink.id == AccountNotice.link_id)
        .where(AccountNotice.user_id == user.id, AccountNotice.closed_at.is_(None))
        .order_by(AccountNotice.created_at.desc(), AccountNotice.id)
    ).all()
    now = clock.now()
    items = []
    for notice, link in rows:
        if notice.kind == LINK:
            if link is None:
                continue
            if link.used_at is not None:
                state, at = "used", link.used_at
            elif link.withdrawn_at is None and link.expires_at > now:
                state, at = "waiting", notice.created_at
            else:
                continue
        else:
            state, at = STATES[notice.kind], notice.created_at
        items.append(
            {
                "id": str(notice.id),
                "state": state,
                "at": at.isoformat(),
                "expires_at": link.expires_at.isoformat() if link and state == "waiting" else None,
                "checked": CHECKED.get(notice.checked or ""),
            }
        )
    return items


TODAY = {
    "waiting": (
        "The operator made a link that can set a new password for your account",
        "If you did not ask for it, cancel the link in Settings › Account & system › Sign-in.",
    ),
    "used": (
        "Your password was set with a link from the operator",
        "If that was not you, see what to do in Settings › Account & system › Sign-in.",
    ),
    "reset": (
        "Your password was reset on the server",
        "If you did not ask for it, see what to do in Settings › Account & system › Sign-in.",
    ),
    "emailed": (
        "Your password was set with a link sent to your email address",
        "If that was not you, see what to do in Settings › Account & system › Sign-in.",
    ),
    "put_back": (
        "Your earlier email address was put back",
        "Confirm it or change it in Settings › Account & system › Sign-in.",
    ),
}


def attention_items(db: Session, user: User) -> list[dict[str, Any]]:
    """Today › Needs attention."""
    return [
        {
            "kind": "account",
            "id": n["id"],
            "course_id": None,
            "title": TODAY[n["state"]][0],
            "text": TODAY[n["state"]][1],
        }
        for n in open_notices(db, user)
    ]


def _own(db: Session, user: User, notice_id: uuid.UUID) -> AccountNotice:
    row = db.scalar(select(AccountNotice).where(AccountNotice.id == notice_id, AccountNotice.user_id == user.id))
    if row is None:
        raise ApiError(404, "not_found", "Notice not found.")
    return row


def close(db: Session, user: User, notice_id: uuid.UUID) -> None:
    row = _own(db, user, notice_id)
    row.closed_at = row.closed_at or clock.now()


def cancel_link(db: Session, user: User, notice_id: uuid.UUID, request_id: str | None) -> bool:
    """The learner stops a sign-in link they did not ask for. False when it had already ended unused."""
    notice = _own(db, user, notice_id)
    # The same row lock as using the link: whichever comes first decides, and the other is told.
    link = db.get(SignInLink, notice.link_id, with_for_update=True) if notice.link_id else None
    if link is None:
        raise ApiError(404, "not_found", "There is no link to cancel.")
    if link.used_at is not None:
        raise ApiError(
            409, "sign_in_link_used", "The link was already used, so your password has changed. See what to do below."
        )
    now = clock.now()
    notice.closed_at = now
    if link.withdrawn_at is not None or link.expires_at <= now:
        return False
    link.withdrawn_at = now
    audit(
        db,
        actor_id=user.id,
        action="auth.sign_in_link_cancelled",
        target_type="user",
        target_id=user.id,
        details={"link_id": str(link.id)},
        request_id=request_id,
    )
    return True
