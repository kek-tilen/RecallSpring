"""Taking the second step off an account whose learner lost everything: the app, the passkeys and the recovery codes
(ADR-016 §1, 2026-12-18).

It would be the easiest way around two-step sign-in, so it is slow and loud. The operator confirms it is them and says
how they know the learner; then nothing happens for 72 hours. The learner gets a message and a notice on Today, and
whoever is signed in to the account or reads its mailbox stops it with one click. After that the second step is gone
and every session ends: the password, or a link by e-mail, opens the account, and the notice shows what else does.
The app has no way to make it shorter. It ends by itself when the account is suspended or deleted, or when the
learner turns two-step sign-in off.

The operator has nobody above them: ``recallspring remove-second-step`` on the server does it at once. Whoever can run
it already controls the database.

Locks go as everywhere: the account, then what belongs to it.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..db import new_session
from ..errors import ApiError
from ..models import SecondStepRemoval, User
from . import account_notices, accounts, addresses, second_step
from .events import audit

WAIT_HOURS = 72


def _open(db: Session, user_id: uuid.UUID) -> SecondStepRemoval | None:
    return db.scalar(
        select(SecondStepRemoval)
        .where(SecondStepRemoval.user_id == user_id, second_step.REMOVAL_WAITS)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def start(db: Session, operator: User, user_id: uuid.UUID, checked: str, request_id: str | None) -> SecondStepRemoval:
    user = accounts.learner(db, operator, user_id, "changed")
    if user.suspended_at is not None:
        raise ApiError(409, "account_suspended", "Resume this account first: its learner must be able to stop this.")
    if second_step.find(db, user.id) is None:
        raise ApiError(409, "second_step_off", "Two-step sign-in is not on for this account.")
    if _open(db, user.id) is not None:
        raise ApiError(409, "removal_waiting", "This is already waiting for this account.")
    now = clock.now()
    row = SecondStepRemoval(
        id=uuid.uuid4(),
        user_id=user.id,
        created_by=operator.id,
        checked=checked,
        created_at=now,
        due_at=now + timedelta(hours=WAIT_HOURS),
    )
    db.add(row)
    db.flush()
    _audit(db, operator.id, "account.second_step_removal_started", user, request_id, checked=checked)
    account_notices.add(db, user.id, account_notices.REMOVAL, removal_id=row.id, checked=checked)
    how = account_notices.CHECKED[checked]
    addresses.tell_removal(db, user, row, f"They say they checked that it was you {how}.")
    return row


def withdraw(db: Session, operator: User, user_id: uuid.UUID, request_id: str | None) -> None:
    """The operator takes it back, e.g. the learner found a recovery code."""
    user = accounts.learner(db, operator, user_id, "changed")
    row = _open(db, user.id)
    if row is None:
        raise ApiError(409, "removal_not_waiting", "Nothing is waiting for this account any more.")
    row.cancelled_at = clock.now()
    _audit(db, operator.id, "account.second_step_removal_withdrawn", user, request_id)


def run_due() -> int:
    """The worker, every 10 minutes: what has waited long enough. Each account in its own transaction."""
    with new_session() as db:
        due = db.scalars(
            select(SecondStepRemoval.user_id).where(second_step.REMOVAL_WAITS, SecondStepRemoval.due_at <= clock.now())
        ).all()
    return sum(_finish(user_id) for user_id in due)


def _finish(user_id: uuid.UUID) -> bool:
    with new_session() as db:
        user = db.get(User, user_id, with_for_update=True)
        row = _open(db, user_id) if user is not None else None  # stopped a moment ago?
        if user is None or row is None or row.due_at > clock.now():
            return False
        row.done_at = clock.now()
        db.flush()
        signed_out = second_step.remove(db, user)
        _audit(db, None, "account.second_step_removed", user, None, signed_out=signed_out)
        account_notices.removal_done(db, row.id)
        addresses.tell(db, user, "second_step_removed")
        db.commit()
        return True


def remove_for_operator(username: str) -> tuple[str, int]:
    """``recallspring remove-second-step``: the operator lost everything. Returns the name and the ended sessions."""
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == username).with_for_update())
        if user is None or user.deleted_at is not None:
            raise ApiError(404, "not_found", f"User {username!r} not found.")
        if user.role != "operator":
            raise ApiError(
                409,
                "not_the_operator",
                f"{username} is a learner. Their second step is removed in Settings › Server › Accounts, where they "
                f"have {WAIT_HOURS} hours to stop it.",
            )
        if second_step.find(db, user.id) is None:
            raise ApiError(409, "second_step_off", f"Two-step sign-in is not on for {username}.")
        signed_out = second_step.remove(db, user)
        _audit(db, None, "account.second_step_removed", user, None, signed_out=signed_out, via="command")
        account_notices.replace(db, user.id, account_notices.STEP_OFF)
        addresses.tell(db, user, "second_step_off")  # the worker sends it
        db.commit()
        return user.username, signed_out


def _audit(
    db: Session, actor: uuid.UUID | None, action: str, user: User, request_id: str | None, **details: object
) -> None:
    audit(
        db,
        actor_id=actor,
        action=action,
        target_type="user",
        target_id=user.id,
        details=details or None,
        request_id=request_id,
    )
