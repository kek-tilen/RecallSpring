"""The operator of a RecallSpring server (ADR-016 §1, 2026-12-06).

Some things belong to the whole server, not to one learner: backups and their cloud copy, the synced folder,
transcriber nodes, invitations and accounts. Only the operator (``users.role``) manages them. Until migration 0065
this was "the oldest account"; that account became the operator, and a new server's first account becomes one
(``models._first_account_operates``), so a self-hosted install with one owner behaves as before.

A suspended account (``users.suspended_at``) cannot sign in, and requests with its sessions or tokens are refused.
"""

from __future__ import annotations

from ..errors import ApiError
from ..models import User


def is_operator(user: User) -> bool:
    return user.role == "operator"


def require_operator(user: User, what: str = "this") -> None:
    """403 ``operator_only`` for everyone but the operator. ``what`` names the thing, e.g. "backups"."""
    if not is_operator(user):
        raise ApiError(403, "operator_only", f"Only the operator of this RecallSpring manages {what}.")


def refuse_suspended(user: User) -> None:
    """Refuse a suspended account, and one that was deleted and waits to be removed (as if it did not exist)."""
    if user.deleted_at is not None:
        raise ApiError(401, "not_authenticated", "Sign in to continue.")
    if user.suspended_at is not None:
        raise ApiError(
            403, "account_suspended", "This account is suspended. Ask the operator of this RecallSpring about it."
        )
