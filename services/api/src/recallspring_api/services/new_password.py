"""Forgotten password: a link for a new one, sent to the account's confirmed address (ADR-016 §1, 2026-12-18).

**Asking** always gets the same answer, and the work is done after it, so neither the text nor the time says whether
an address has an account. An address without one gets nothing: otherwise anybody could write to strangers through
this server. Three messages an hour and six a day to one address, and at most a third of the server's daily limit, so
that nobody can use up the messages codes and invitations need.

**The link** works once, for an hour. Opening it changes nothing. A new password ends every session, every assistant
that signed in and every other link that could set one; passkeys and connector tokens stay, and the page then shows
them so that unknown ones can be removed. With two-step sign-in on, the link also needs the second step.

**Who gets no link,** but a message that says why:

- the operator without two-step sign-in: their account runs the server, so a mailbox alone must not open it;
- an account whose address was put back from a message (addresses.py): someone in an old, broken-into mailbox could
  otherwise put it back and then take the account. It lasts until someone inside the account confirms the address;
  waiting does not help;
- an account that is closed completely (suspension.py). A suspended learner gets one: they may export their data.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..db import new_session
from ..errors import ApiError
from ..models import MailCode, User
from ..security import hash_password
from . import account_notices, accounts, addresses, mail, oauth, second_step, suspension
from .events import audit
from .operators import is_operator

log = logging.getLogger(__name__)

PURPOSE = "new_password"
MINUTES = 60
PER_ADDRESS = ((3, timedelta(hours=1)), (6, timedelta(days=1)))
WHERE = "Settings › Account & system › Sign-in"


def send_link(email: str) -> None:
    """Answer a request, after the page was answered. Never raises, and never writes the address to a log."""
    try:
        with new_session() as db:
            _send_link(db, email)
            db.commit()
    except Exception as exc:  # noqa: BLE001 - the kind only: a database error quotes the address
        log.warning("a link for a new password was not sent: %s", type(exc).__name__)
    mail.deliver()


def _too_many(db: Session, email: str) -> bool:
    now = clock.now()
    mine = (func.lower(MailCode.email) == email.lower(), MailCode.purpose == PURPOSE)
    return any(
        (db.scalar(select(func.count(MailCode.id)).where(*mine, MailCode.created_at > now - span)) or 0) >= limit
        for limit, span in PER_ADDRESS
    )


def _send_link(db: Session, email: str) -> None:
    user = db.scalar(
        select(User).where(func.lower(User.email) == email.lower(), User.deleted_at.is_(None)).with_for_update()
    )
    if user is None or user.email is None or _too_many(db, user.email):
        return
    if mail.password_links_today(db) >= mail.share():
        log.warning("a link for a new password was not sent: today's share of messages for them is used up")
        return
    now = clock.now()
    addresses.end_password_links(db, user.id, now)
    ends, code = now + timedelta(minutes=MINUTES), secrets.token_urlsafe(24)
    refused = _refused(db, user)
    db.add(
        MailCode(
            purpose=PURPOSE,
            user_id=user.id,
            email=user.email,
            code_sha256=_digest(code),
            created_at=now,
            expires_at=ends,
            used_at=now if refused else None,  # counted against the limits, never usable
        )
    )
    asked = f"Someone, perhaps you, asked for a new password for the RecallSpring account {user.username}."
    if refused:
        kind, subject, then = refused
        paragraphs = [asked, *then, "If you did not ask for it, you do not need to do anything: nothing was changed."]
    else:
        kind, subject = "password_link", "Choose a new RecallSpring password"
        url = mail.link("/new-password", "code", code)
        paragraphs = [
            asked,
            f"Choose it here. The link works once, for 1 hour:\n{url}",
            "If you did not ask for it, ignore this message: your password stays as it is. Do not give the link to "
            "anyone.",
        ]
    mail.enqueue(db, kind, user.email, subject, paragraphs, user_id=user.id, expires_at=ends)


def _refused(db: Session, user: User) -> tuple[str, str, list[str]] | None:
    """Why this account gets no link: (kind of message, subject, what to do instead)."""
    if suspension.closed(db, user):
        return (
            "password_link_suspended",
            "Your RecallSpring account is suspended",
            ["Nobody can sign in to the account now, so its password cannot be changed. Write to the operator."],
        )
    if is_operator(user) and second_step.find(db, user.id) is None:
        return (
            "password_link_operator",
            "A new password for the operator's account",
            [
                "This account runs the server, so its password is not changed by email. Sign in with a passkey and "
                f"change it in {WHERE}, or run this on the server:\nrecallspring reset-password --username "
                f"{user.username}"
            ],
        )
    if user.email_put_back_at is not None:
        return (
            "password_link_paused",
            "Your RecallSpring password cannot be changed by email now",
            [
                "The account may have been in somebody else's hands, and nobody has confirmed this address inside it "
                "since. Until then a link by email would be unsafe.",
                f"Sign in with your password or a passkey and confirm the address in {WHERE} › Email. If you cannot "
                "sign in, write to the operator.",
            ],
        )
    return None


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _open(db: Session, code: str) -> tuple[MailCode, User] | None:
    if not code or len(code) > accounts.MAX_CODE_CHARS:
        return None
    row = db.scalar(
        select(MailCode)
        .where(MailCode.code_sha256 == _digest(code), MailCode.purpose == PURPOSE)
        .execution_options(populate_existing=True)
    )
    if row is None or row.user_id is None or row.used_at is not None or row.expires_at <= clock.now():
        return None
    user = db.get(User, row.user_id)
    # The same checks as when it was sent: the address, its standing or the account may have changed since.
    if user is None or user.deleted_at is not None or (user.email or "").lower() != row.email.lower():
        return None
    return None if _refused(db, user) else (row, user)


def link_user(db: Session, code: str) -> User | None:
    """The account a usable link is for (the page names it), or None."""
    found = _open(db, code)
    return found[1] if found else None


def use_link(db: Session, code: str, new_password: str, prove: Callable[[User], str | None]) -> tuple[User, str | None]:
    """Set the new password once. The account's row is the lock: of two uses at once, the second finds it used.
    ``prove`` is the second step, as in ``accounts.use_sign_in_link``."""
    invalid = ApiError(
        403, "password_link_invalid", "This link no longer works: it was used, it expired, or a newer one replaced it."
    )
    found = _open(db, code)
    if found is None:
        raise invalid
    user_id: uuid.UUID = found[1].id
    now = clock.now()
    accounts.withdraw_sign_in_links(db, user_id, now)  # first, as when one is used: link rows before the account's
    db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))
    found = _open(db, code)
    if found is None:
        raise invalid
    row, user = found
    second = prove(user)
    row.used_at = now
    addresses.end_password_links(db, user.id, now)
    user.password_hash = hash_password(new_password)
    user.password_changed_at = now
    signed_out = accounts.end_sessions(db, user.id, now)
    oauth.end_grants(db, user.id, "password_changed")
    account_notices.add(db, user.id, account_notices.BY_EMAIL)
    audit(
        db,
        actor_id=user.id,
        action="auth.password_reset_by_email",
        target_type="user",
        target_id=user.id,
        details={"signed_out": signed_out},
    )
    addresses.tell(db, user, "password_by_email")
    return user, second
