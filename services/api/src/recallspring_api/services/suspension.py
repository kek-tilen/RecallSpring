"""Suspending a learner: why, what they can still do, and deleting the account after 14 days (ADR-016 §1, 2026-12-20).

**Suspended** means shut out of RecallSpring, not out of one's own data. Every session and assistant ends at once.
The learner can sign in again, but sees one page only: why, whom to write to, *Export* and *Delete account*. The
few routes behind it ask for ``deps.leaving_ctx``; everything else refuses with ``account_suspended``, so a new route
is closed until somebody opens it (tests/test_suspension.py goes over all of them).

**Closed completely** is for an account somebody else got into: there the one page would give a thief a copy of
everything and the button that deletes it. Nobody signs in. When it is resumed, the old password and the passkeys can
be made to stop working, so that only a new sign-in link opens it. An account suspended before there was a reason
(no row here) counts as closed completely, as it was then.

**The reason** is needed: which kind, and what happened, in the operator's words. The learner reads both on the page
and in the message. It is a decision of a person.

**Deleting** a learner's account is planned 14 days ahead, as the terms of use promise: the account is suspended until
then, the learner is told at once and again 3 days before, and the operator can take it back. Only what the learner
asked for, or what the law or somebody's safety needs, happens at once (``accounts.delete_account``).

Locks go as everywhere: the account, then what belongs to it.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import clock
from ..db import new_session
from ..errors import ApiError
from ..models import Passkey, Suspension, User
from ..security import hash_password
from . import accounts, addresses, mail
from .events import audit

NOTICE_DAYS = 14
REMIND_DAYS = 3
AFTER_REMINDER = timedelta(days=2)  # at least this long between the reminder and the deletion

GROUNDS = {
    "not_allowed": "Something the terms of use do not allow",
    "content": "Material that may not be kept here",
    "safety": "The safety of the server or of other people",
    "other": "Another reason",
}


def find(db: Session, user_id: uuid.UUID) -> Suspension | None:
    return db.scalar(
        select(Suspension)
        .where(Suspension.user_id == user_id, Suspension.ended_at.is_(None))
        .execution_options(populate_existing=True)
    )


def closed(db: Session, user: User) -> bool:
    """Nobody signs in to it, also not for an export."""
    if user.suspended_at is None:
        return False
    row = find(db, user.id)
    return row is None or row.closed


def refuse_closed(db: Session, user: User) -> None:
    """For signing in and for the routes a suspended learner may still use."""
    if user.deleted_at is not None:
        raise ApiError(401, "not_authenticated", "Sign in to continue.")
    if closed(db, user):
        raise ApiError(
            403, "account_suspended", "This account is suspended. Write to the operator of this RecallSpring about it."
        )


def view(db: Session, user: User) -> dict[str, Any] | None:
    """What the learner reads on their page."""
    row = find(db, user.id) if user.suspended_at is not None else None
    if row is None:
        return None
    return {
        "since": row.created_at.isoformat(),
        "ground": row.ground,
        "ground_text": GROUNDS[row.ground],
        "reason": row.reason,
        "delete_at": row.delete_at.isoformat() if row.delete_at else None,
    }


# ---------------------------------------------------------------- the operator


def suspend(
    db: Session,
    operator: User,
    user_id: uuid.UUID,
    ground: str,
    reason: str,
    closed: bool,
    request_id: str | None,
    delete_at: datetime | None = None,
) -> User:
    user = accounts.learner(db, operator, user_id, "suspended")
    if user.deleted_at is not None:
        raise ApiError(404, "not_found", "Account not found.")
    if user.suspended_at is not None:
        raise ApiError(409, "already_suspended", "This account is already suspended.")
    now = clock.now()
    user.suspended_at = now
    row = _new(db, operator, user, ground, reason, closed, now)
    row.delete_at = delete_at
    sessions, tokens = accounts.shut_out(db, user.id, now)
    _audit(
        db,
        operator.id,
        "account.suspended",
        user,
        request_id,
        ground=ground,
        closed=closed,
        sessions=sessions,
        connector_tokens=tokens,
    )
    _tell_suspended(db, user, row)
    return user


def _new(db: Session, operator: User, user: User, ground: str, reason: str, closed: bool, now: datetime) -> Suspension:
    row = Suspension(
        id=uuid.uuid4(),
        user_id=user.id,
        created_by=operator.id,
        ground=ground,
        reason=reason,
        closed=closed,
        created_at=now,
    )
    db.add(row)
    db.flush()
    return row


def resume(db: Session, operator: User, user_id: uuid.UUID, new_password: bool, request_id: str | None) -> User:
    """``new_password``: somebody else may know the old one, so it and the passkeys stop working and everyone is signed
    out. Only a sign-in link from the operator opens the account then, not a link by e-mail: they may have changed the
    address too, so it has to be confirmed inside the account first (``email_put_back_at``, addresses.py)."""
    user = accounts.learner(db, operator, user_id, "resumed")
    if user.suspended_at is None:
        return user
    now = clock.now()
    user.suspended_at = None
    row = find(db, user.id)
    if row is not None:
        row.ended_at = now
    if new_password:
        user.password_hash = hash_password(secrets.token_urlsafe(32))
        user.password_changed_at = now
        db.execute(delete(Passkey).where(Passkey.user_id == user.id))
        if user.email is not None:
            user.email_put_back_at = now
            addresses.end_password_links(db, user.id, now)
        accounts.end_sessions(db, user.id, now)
    _audit(db, operator.id, "account.resumed", user, request_id, new_password=new_password)
    addresses.tell(db, user, "resumed_new_password" if new_password else "resumed")
    return user


def plan_deletion(
    db: Session,
    operator: User,
    user_id: uuid.UUID,
    typed: str,
    given: tuple[str, str, bool] | None,
    request_id: str | None,
) -> User:
    """Delete the account in 14 days. ``given`` (ground, reason, closed) suspends it now; an account that is already
    suspended keeps its reason."""
    user = accounts.learner(db, operator, user_id, "deleted")
    if user.deleted_at is not None:
        raise ApiError(404, "not_found", "Account not found.")
    accounts.typed_name_matches(user, typed)
    delete_at = clock.now() + timedelta(days=NOTICE_DAYS)
    row = find(db, user.id) if user.suspended_at is not None else None
    if row is None and given is None:
        raise ApiError(422, "reason_needed", "Say why: the learner reads it.")
    if user.suspended_at is None:
        assert given is not None
        suspend(db, operator, user_id, *given, request_id, delete_at=delete_at)
    else:
        if row is None:  # suspended before there was a reason
            assert given is not None
            row = _new(db, operator, user, *given, clock.now())
        if row.delete_at is not None:
            raise ApiError(409, "deletion_planned", "This account is already going to be deleted.")
        row.delete_at, row.reminded_at = delete_at, None
        _tell(db, user, "deletion_planned", row)
    _audit(db, operator.id, "account.deletion_planned", user, request_id, delete_at=delete_at.isoformat())
    return user


def keep(db: Session, operator: User, user_id: uuid.UUID, request_id: str | None) -> User:
    """The account is not deleted after all. It stays suspended until it is resumed."""
    user = accounts.learner(db, operator, user_id, "changed")
    row = find(db, user.id)
    if row is None or row.delete_at is None or user.deleted_at is not None:
        raise ApiError(409, "deletion_not_planned", "This account is not going to be deleted.")
    row.delete_at = row.reminded_at = None
    _audit(db, operator.id, "account.deletion_withdrawn", user, request_id)
    _tell(db, user, "deletion_withdrawn", row)
    return user


# ---------------------------------------------------------------- the worker


def run_due() -> int:
    """Every 10 minutes: remind 3 days before, then delete. Each account in its own transaction."""
    with new_session() as db:
        soon = db.scalars(
            select(Suspension.user_id).where(
                Suspension.ended_at.is_(None), Suspension.delete_at <= clock.now() + timedelta(days=REMIND_DAYS)
            )
        ).all()
    return sum(_step(user_id) for user_id in soon)


def _step(user_id: uuid.UUID) -> bool:
    with new_session() as db:
        user = db.get(User, user_id, with_for_update=True)
        row = find(db, user_id) if user is not None else None  # taken back a moment ago?
        now = clock.now()
        if user is None or row is None or row.delete_at is None or user.suspended_at is None or user.deleted_at:
            return False
        if row.reminded_at is None:
            row.reminded_at = now
            # The server may have been off: then the learner could not export either, and gets two more days.
            row.delete_at = max(row.delete_at, now + AFTER_REMINDER)
            _tell(db, user, "deletion_soon", row)
        elif row.delete_at <= now:
            accounts.mark_for_removal(db, user, None, None, planned=True)
            addresses.tell(db, user, "deleted_by_operator")
        else:
            return False
        db.commit()
        return True


# ---------------------------------------------------------------- telling the learner


def _day(user: User, at: datetime) -> str:
    local = at.astimezone(ZoneInfo(user.timezone))
    return f"{local.day} {local:%B %Y}"


_PERSON = "A person decided this, not a program."
_DISAGREE = "If you do not agree, write to the operator and say why. You can also take it to a court."


def _why(row: Suspension) -> str:
    return f"Why: {GROUNDS[row.ground]}.\n{row.reason}"


def _data(row: Suspension) -> str:
    before = " before that day" if row.delete_at is not None else ""
    if row.closed:
        return f"Nobody can sign in to it for now. If you want a copy of your data, write to the operator{before}."
    return (
        f"You can still sign in to export your data{before} or to delete the account. Nothing else works until it is "
        "resumed."
    )


def _tell_suspended(db: Session, user: User, row: Suspension) -> None:
    paragraphs = [f"The operator suspended your RecallSpring account {user.username}. Nothing was deleted.", _why(row)]
    if row.delete_at is not None:
        paragraphs.append(f"The account will be deleted on {_day(user, row.delete_at)}, with everything in it.")
    paragraphs += [_data(row), f"{_PERSON} {_DISAGREE}"]
    _send(db, user, "suspended", "Your RecallSpring account is suspended", paragraphs)


def _tell(db: Session, user: User, kind: str, row: Suspension) -> None:
    name = user.username
    if kind == "deletion_withdrawn":
        what = f"The operator will not delete your RecallSpring account {name} after all. It is still suspended."
        _send(db, user, kind, "Your RecallSpring account will not be deleted", [what, _data(row)])
        return
    assert row.delete_at is not None
    day = _day(user, row.delete_at)
    what = f"Your suspended RecallSpring account {name} will be deleted on {day}, with everything in it."
    _send(
        db,
        user,
        kind,
        f"Your RecallSpring account will be deleted on {day}",
        [what, _data(row), _why(row), f"{_PERSON} {_DISAGREE}"],
    )


def _send(db: Session, user: User, kind: str, subject: str, paragraphs: list[str]) -> None:
    if user.email and mail.ready():
        mail.enqueue(db, kind, user.email, subject, paragraphs, user_id=user.id, notice=True)


def _audit(db: Session, actor: uuid.UUID, action: str, user: User, request_id: str | None, **details: object) -> None:
    """What happened, without the reason: the audit outlives the account."""
    audit(
        db,
        actor_id=actor,
        action=action,
        target_type="user",
        target_id=user.id,
        details=details or None,
        request_id=request_id,
    )
