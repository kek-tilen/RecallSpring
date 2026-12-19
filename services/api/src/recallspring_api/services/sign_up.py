"""Making an account without an invitation (ADR-016 §1, 2026-12-19). Closed unless the operator opens it.

**Two locks.** The server has to allow it (``RS_OPEN_SIGN_UP=true``, which no page can change), and the operator opens
it in Settings › Server after confirming it is them. Closing takes one click and works at once, also for someone who is
just filling in the form. A wrong click or a borrowed session alone therefore opens nothing.

**Ready first.** It opens only when everything in ``checks`` holds: e-mail works, the operator and the terms of use are
named, the number of accounts is capped, backups succeed and the learners' disk has room.

**Two limits** the operator sets: accounts altogether (open invitations count, so a place promised to someone is never
given away) and new ones in 24 hours, which slows a wave of made-up accounts down until somebody looks.

**It pauses itself** (``pause``) at either limit, when the disk is 70 % full, backups are a day late or e-mail does not
go out, and goes on by itself when that is over. The pause is worked out when it is asked for, never stored.

**The way in:** an address, six digits sent to it, then a sign-in name and a password. The answer is the same whether
or not the address has an account here; only its mailbox learns it. Anybody can type somebody else's address, so codes
are limited per address, per started sign-up, per visitor and, for everyone together, to a third of the day's e-mail:
forgotten passwords have a third of their own, and the last one stays for invitations and notices.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .. import backup, clock
from ..config import get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import OpenSignUp, SignUp, User
from . import accounts, addresses, mail
from .events import audit

TOTAL = 100  # suggested the first time
DAILY = 10
MAX_LIMIT = 100_000
DAY = timedelta(days=1)
LASTS = timedelta(hours=2)  # from the first code to the account
KEEP = timedelta(days=1)  # longer than a day back: the limit of 24 hours counts these rows

# What each pause means to the operator. The public page never says why.
REASONS = {
    "not_ready": "Something it needs is missing now. See the list below.",
    "accounts_full": "Every place is taken. Raise the number of accounts to go on.",
    "daily_limit": "Today's number of new accounts is reached. It goes on by itself.",
    "disk": "The learners' disk is 70 % full. It goes on once there is room.",
    "backup": "Backups are late. It goes on after the next good one.",
    "mail": "Email does not go out. It goes on once it does.",
    "mail_share": "Today's share of email for sign-up is used up. Someone may be asking for codes in bulk.",
}
STOPS_FINISHING = ("accounts_full", "daily_limit", "disk")  # the others do not matter to someone with a code


def _row(db: Session, lock: bool = False) -> OpenSignUp | None:
    query = select(OpenSignUp).limit(1)
    return db.scalar(query.with_for_update() if lock else query)


def allowed() -> bool:
    s = get_settings()
    return s.open_sign_up and s.deployment == "cloud"


# ---------------------------------------------------------------- whether it can be open


def _backups_work() -> bool:
    """A good backup, and the next one not more than a day late."""
    if not get_settings().backup_enabled or backup.folder_missing():
        return False
    last = backup._parse(backup.read_status().get("last_success_at"))  # noqa: SLF001 - same package
    if last is None:
        return False
    due = backup.next_due_at(last)
    return due is None or clock.now() <= due + backup.OVERDUE_AFTER


def _mail_fails(db: Session) -> bool:
    """Looks an hour back only: with no other messages, the next visitor's code shows whether it works again."""
    return mail.stuck(db, timedelta(hours=1)) or mail.limit_reached(db)


def _disk_has_room() -> bool:
    try:
        return accounts.learners_disk().share < accounts.TELL_AT
    except OSError:
        return False


def checks(db: Session) -> list[dict[str, Any]]:
    """What has to hold before it opens, in the order the page shows it."""
    s = get_settings()
    return [
        {"key": "mail", "ok": mail.ready() and not _mail_fails(db), "label": "Email is set up and goes out"},
        {
            "key": "operator",
            "ok": bool(s.operator_name and s.operator_contact),
            "label": "Your name and contact are shown (RS_OPERATOR_NAME, RS_OPERATOR_CONTACT)",
        },
        {"key": "terms", "ok": bool(s.terms_url), "label": "The terms of use are published (RS_TERMS_URL)"},
        {"key": "max_accounts", "ok": s.max_accounts is not None, "label": "The server has a limit (RS_MAX_ACCOUNTS)"},
        {
            "key": "backup",
            "ok": _backups_work() and not backup._failed_last(backup.read_status()),  # noqa: SLF001 - same package
            "label": "The last backup succeeded",
        },
        {"key": "disk", "ok": _disk_has_room(), "label": "The learners' disk is less than 70 % full"},
    ]


def _since(db: Session, now: datetime) -> int:
    """Accounts made by signing up in the last 24 hours, also those that were deleted again."""
    return int(db.scalar(select(func.count(SignUp.id)).where(SignUp.used_at > now - DAY)) or 0)


def _places_left(db: Session, row: OpenSignUp) -> int:
    limit = min(row.total_limit, get_settings().max_accounts or row.total_limit)
    return max(0, limit - accounts.places_taken(db))


def pause(db: Session, row: OpenSignUp) -> str | None:
    """Why nobody can sign up right now although it is open (a key of ``REASONS``), or None."""
    s = get_settings()
    if not (mail.ready() and s.operator_name and s.operator_contact and s.terms_url and s.max_accounts):
        return "not_ready"
    if _places_left(db, row) == 0:
        return "accounts_full"
    if _since(db, clock.now()) >= row.daily_limit:
        return "daily_limit"
    if not _disk_has_room():
        return "disk"
    if not _backups_work():
        return "backup"
    if _mail_fails(db):
        return "mail"
    if mail.sign_up_codes_today(db) >= mail.share():
        return "mail_share"
    return None


def open_now(db: Session) -> bool:
    """For the sign-in page: whether it offers *Create an account*."""
    if not allowed():
        return False
    row = _row(db)
    return row is not None and row.opened_at is not None and pause(db, row) is None


def trouble(db: Session) -> tuple[str, str] | None:
    """For the operator's phone: (reason, text) while it is open but paused."""
    row = _row(db) if allowed() else None
    if row is None or row.opened_at is None or (reason := pause(db, row)) is None:
        return None
    return reason, REASONS[reason]


# ---------------------------------------------------------------- the operator


def view(db: Session) -> dict[str, Any]:
    row, now = _row(db), clock.now()
    is_open = allowed() and row is not None and row.opened_at is not None
    reason = pause(db, row) if is_open and row is not None else None
    week = select(func.count(User.id)).where(User.joined_by == "sign_up", User.created_at > now - 7 * DAY)
    return {
        "allowed": allowed(),
        "state": "paused" if reason else "open" if is_open else "closed",
        "reason": reason,
        "text": REASONS[reason] if reason else None,
        "opened_at": row.opened_at.isoformat() if is_open and row and row.opened_at else None,
        "total": row.total_limit if row else min(TOTAL, get_settings().max_accounts or TOTAL),
        "daily": row.daily_limit if row else DAILY,
        "places_taken": accounts.places_taken(db),
        "places_left": _places_left(db, row) if is_open and row else None,
        "day": _since(db, now),
        "week": int(db.scalar(week) or 0),
        "checks": checks(db) if allowed() else [],
    }


def open_up(db: Session, operator: User, total: int, daily: int, request_id: str | None) -> None:
    """Open it, or change the limits while it is open. The route has already asked whether it is them."""
    if not allowed():
        raise ApiError(
            403,
            "sign_up_not_allowed",
            "This server does not allow open sign-up. On the server, set RS_OPEN_SIGN_UP=true and restart.",
        )
    most = get_settings().max_accounts
    if most is not None and total > most:
        raise ApiError(422, "sign_up_limit", f"This server takes at most {most} accounts (RS_MAX_ACCOUNTS).")
    accounts.lock_places(db)
    row = _row(db, lock=True)
    if row is None or row.opened_at is None:
        missing = [c["key"] for c in checks(db) if not c["ok"]]
        if missing:
            raise ApiError(
                409, "sign_up_not_ready", "Sign-up cannot open yet. See what is missing.", {"missing": missing}
            )
    if row is None:
        row = OpenSignUp(id=uuid.uuid4(), total_limit=total, daily_limit=daily)
        db.add(row)
    changed = row.opened_at is not None
    row.total_limit, row.daily_limit = total, daily
    row.opened_at = row.opened_at or clock.now()
    db.flush()
    audit(
        db,
        actor_id=operator.id,
        action="sign_up.changed" if changed else "sign_up.opened",
        details={"total": total, "daily": daily},
        request_id=request_id,
    )


def close(db: Session, operator: User, request_id: str | None) -> None:
    row = _row(db, lock=True)
    if row is None or row.opened_at is None:
        return
    row.opened_at = None
    db.flush()
    audit(db, actor_id=operator.id, action="sign_up.closed", request_id=request_id)


# ---------------------------------------------------------------- the visitor


def _closed() -> ApiError:
    return ApiError(
        403, "sign_up_closed", "New accounts cannot be made here right now. You can ask for an invitation instead."
    )


def _started(db: Session, token: str | None) -> SignUp | None:
    if not token or len(token) > accounts.MAX_CODE_CHARS:
        return None
    query = select(SignUp).where(SignUp.token_sha256 == accounts.digest(token)).with_for_update()
    row = db.scalar(query)
    return row if row is not None and row.used_at is None and row.expires_at > clock.now() else None


def send_code(db: Session, email: str, token: str | None) -> str:
    """Send a code to ``email`` and return the token the page keeps (the same one when it asks again)."""
    email = mail.check_address(email)
    if not open_now(db):
        raise _closed()
    row = _started(db, token)
    if row is None:
        token = accounts.new_code()
        now = clock.now()
        row = SignUp(id=uuid.uuid4(), token_sha256=accounts.digest(token), created_at=now, expires_at=now + LASTS)
        db.add(row)
        db.flush()
    addresses.start_sign_up(db, row, email)
    assert token is not None
    return token


def finish(db: Session, token: str, code: str, new: accounts.NewAccount) -> User:
    """Make the account. The address is confirmed before anything is said about the sign-in name, so nobody can try
    names without a mailbox of their own. Places are counted last, one new account at a time."""
    row = _row(db) if allowed() else None
    if row is None or row.opened_at is None:
        raise _closed()
    started = _started(db, token)
    if started is None:
        raise ApiError(403, "sign_up_expired", "This took too long. Start again with your email address.")
    email = addresses.sign_up_address(db, started, code)
    accounts.lock_places(db)
    if pause(db, row) in STOPS_FINISHING:
        raise _closed()
    user = accounts.make_learner(db, new, email, "sign_up", {})
    started.used_at = clock.now()
    return user


def expire() -> None:
    """The worker's round: started sign-ups go a day after they ended, with the codes sent for them. Where the server
    stopped allowing it, it is closed for good, so a later change of the setting alone opens nothing."""
    with new_session() as db:
        db.execute(delete(SignUp).where(SignUp.expires_at <= clock.now() - KEEP))
        if not allowed():
            db.execute(update(OpenSignUp).where(OpenSignUp.opened_at.isnot(None)).values(opened_at=None))
        db.commit()
