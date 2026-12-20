"""The operator of a RecallSpring server (ADR-016 §1, 2026-12-06).

Some things belong to the whole server, not to one learner: backups and their cloud copy, the synced folder,
transcriber nodes, invitations and accounts. Only the operator (``users.role``) manages them. Until migration 0065
this was "the oldest account"; that account became the operator, and a new server's first account becomes one
(``models._first_account_operates``), so a self-hosted install with one owner behaves as before.

On a server for many learners (``deployment = cloud``) that power also needs two-step sign-in (2026-12-18): until it is
on, everything that asks ``require_operator`` refuses with ``second_step_required``. The operator still signs in,
studies and reaches their own settings, where it is turned on; then it cannot be turned off, only replaced
(second_step.py). On one's own server it is a suggestion, not a condition.

A suspended account (``users.suspended_at``) uses nothing of RecallSpring: requests with its sessions or tokens are
refused, except for the one page where its learner takes their data and goes (services/suspension.py).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import object_session

from ..config import get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import SecondStep, User


def is_operator(user: User) -> bool:
    return user.role == "operator"


def require_operator(user: User, what: str = "this") -> None:
    """403 ``operator_only`` for everyone but the operator. ``what`` names the thing, e.g. "backups"."""
    if not is_operator(user):
        raise ApiError(403, "operator_only", f"Only the operator of this RecallSpring manages {what}.")
    if needs_second_step(user) and not _has_second_step(user):
        raise ApiError(
            403,
            "second_step_required",
            "First turn on two-step sign-in in Settings › Account & system › Sign-in. The operator of a server for "
            "many learners needs it.",
        )


def needs_second_step(user: User) -> bool:
    return is_operator(user) and get_settings().deployment == "cloud"


def _has_second_step(user: User) -> bool:
    query = select(SecondStep.id).where(SecondStep.user_id == user.id)
    db = object_session(user)
    if db is not None:
        return db.scalar(query) is not None
    with new_session() as own:
        return own.scalar(query) is not None


def refuse_suspended(user: User) -> None:
    """Refuse a suspended account, and one that was deleted and waits to be removed (as if it did not exist)."""
    if user.deleted_at is not None:
        raise ApiError(401, "not_authenticated", "Sign in to continue.")
    if user.suspended_at is not None:
        raise ApiError(
            403, "account_suspended", "This account is suspended. Write to the operator of this RecallSpring about it."
        )
