"""Invitations, accounts and getting back in (ADR-016 §1 and §3a, 2026-12-06).

The operator lets people in with an **invitation**: a link that works once, for 7 days. Its code travels after ``#``
(as the first-run setup link's does), so it never reaches a server log; only a SHA-256 of it is kept, and the link is
shown to the operator once. When someone uses it, the invitation records which account it made (``used_by``).
With e-mail set up (mail.py) RecallSpring can send the link itself; nobody else sees it then, so it also confirms the
address.

The operator sees the **accounts**: name, since when, last active, the space their files take, and whether they are
suspended. Never their material: no file names, courses or notes.

**Suspend** and *Resume* are in services/suspension.py. A learner who forgot their password gets a
**sign-in link** from the operator: once, within 24 hours, it lets them choose a new password; the operator never
sees or sets a password.

**How full the server may get** (§3a): allowances are not reserved. At 70 % of the learners' disk the operator is
told; at 80 % new invitations stop. ``RS_MAX_ACCOUNTS`` caps the accounts (open invitations count, so the operator
cannot hand out more links than there are places). Places are counted and given away one at a time (``lock_places``),
so two people never get the last one.

Where the operator opened it, an account can also be made without an invitation: services/sign_up.py.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from .. import clock, proxy_check
from ..config import PRIVACY_URL, get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import (
    AuthSession,
    ConnectorToken,
    Course,
    Invitation,
    MailMessage,
    Note,
    SecondStep,
    SecondStepRemoval,
    SignInLink,
    Source,
    Suspension,
    User,
)
from ..security import fold_username, hash_password
from . import account_notices, addresses, mail, oauth, removed, second_step, space, terms, timezones
from .events import audit
from .operators import is_operator

log = logging.getLogger(__name__)

INVITATION_DAYS = 7
SIGN_IN_LINK_HOURS = 24
TELL_AT = 0.70  # the operator is told (Today)
STOP_AT = 0.80  # new invitations stop; everyone already here carries on
NEAR_LIMIT = 0.90  # an account this close to its allowance is marked in the list
TOUCH_EVERY = timedelta(minutes=15)
MAX_CODE_CHARS = 64
LIST_INVITATIONS = 50
EMPTY_AFTER = timedelta(days=60)  # an account with nothing in it, unused this long, is marked in the list
PLACES_LOCK = 727_170_005  # pg advisory lock: one new account or invitation at a time while places are counted


# ---------------------------------------------------------------- codes


def new_code() -> str:
    """192 random bits, URL-safe. Only ever in a link (never typed), so no friendlier alphabet is needed."""
    return secrets.token_urlsafe(24)


def digest(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


def _plausible(code: str | None) -> bool:
    return bool(code) and len(code or "") <= MAX_CODE_CHARS


# ---------------------------------------------------------------- how full the server is


@dataclass(frozen=True)
class Disk:
    used: int
    total: int

    @property
    def share(self) -> float:
        return self.used / self.total if self.total else 0.0


def learners_disk() -> Disk:
    """The disk that holds the learners' files (``storage_dir``; §3a puts it on its own disk)."""
    path = Path(get_settings().storage_dir)
    while not path.exists() and path.parent != path:
        path = path.parent
    usage = shutil.disk_usage(path)
    return Disk(used=usage.used, total=usage.total)


def _account_count(db: Session) -> int:
    return int(db.scalar(select(func.count(User.id)).where(User.deleted_at.is_(None))) or 0)


def _open_invitations(db: Session, now: datetime | None = None) -> int:
    now = now or clock.now()
    return int(
        db.scalar(
            select(func.count(Invitation.id)).where(
                Invitation.used_at.is_(None), Invitation.withdrawn_at.is_(None), Invitation.expires_at > now
            )
        )
        or 0
    )


def lock_places(db: Session) -> None:
    """Until the transaction ends nobody else can take a place."""
    db.execute(select(func.pg_advisory_xact_lock(PLACES_LOCK)))


def places_taken(db: Session) -> int:
    """Accounts and open invitations: a place promised to someone is taken."""
    return _account_count(db) + _open_invitations(db)


def invitations_stopped(db: Session, disk: Disk | None = None) -> str | None:
    """Why no new invitation can be made right now (``disk_full`` or ``accounts_full``), or None."""
    disk = disk or learners_disk()
    if disk.share >= STOP_AT:
        return "disk_full"
    limit = get_settings().max_accounts
    if limit is not None and places_taken(db) >= limit:
        return "accounts_full"
    return None


def server_view(db: Session) -> dict[str, Any]:
    disk = learners_disk()
    accounts = _account_count(db)
    live = db.scalars(select(User).where(User.deleted_at.is_(None))).all()
    used = {u.id: space.usage(db, u)["used_bytes"] for u in live}
    stopped = invitations_stopped(db, disk)
    state = "full" if disk.share >= STOP_AT else "told" if disk.share >= TELL_AT else "ok"
    return {
        "disk": {
            "used_bytes": disk.used,
            "total_bytes": disk.total,
            "share": round(disk.share, 4),
            "state": state,
            "tell_at": TELL_AT,
            "stop_at": STOP_AT,
        },
        "accounts": {
            "count": accounts,
            "max": get_settings().max_accounts,
            "average_bytes": (sum(used.values()) // accounts) if accounts else 0,
            "allowance_bytes": space.allowance(),
        },
        "invitations": {"open": _open_invitations(db), "stopped": stopped, "days": INVITATION_DAYS},
        "deployment": get_settings().deployment,
        "install": install_kind(),
        "background": _background(db),
        "proxy_warning": proxy_check.warning(),
    }


def install_kind() -> str:
    """How this server was installed, so the page names the right commands: the Docker image sets RS_IMAGE_VERSION
    (docs/install-docker.md), the Windows install runs from scripts\\start-local.ps1, anything else from the source."""
    if os.environ.get("RS_IMAGE_VERSION"):
        return "docker"
    return "windows" if os.name == "nt" else "source"


def _background(db: Session) -> dict[str, Any]:
    """Background work for the operator (ADR-016 §7): the worker, its queue, the last backup and how often the
    per-learner request limit answered today. Numbers only, no names or titles."""
    from .. import backup, limits, runtime
    from ..ingest import jobs

    return {
        "worker": runtime.worker_status()["state"],
        **jobs.queue_view(db),
        "last_backup_at": backup.read_status().get("last_success_at"),
        "limited_today": limits.limited.view(),
        "requests_per_minute": get_settings().learner_requests_per_minute,
    }


def attention_item() -> dict[str, Any] | None:
    """For the operator's Today: the learners' disk is 70 % full or more."""
    try:
        disk = learners_disk()
    except OSError:
        return None
    if disk.share < TELL_AT:
        return None
    percent = int(disk.share * 100)
    stopped = disk.share >= STOP_AT
    return {
        "kind": "server_disk",
        "id": "server_disk",
        "course_id": None,
        "title": f"The learners' disk is {percent} % full",
        "text": (
            "New invitations are stopped; everyone already here carries on. Make room or add a disk: Settings › Server."
            if stopped
            else "At 80 % new invitations stop. Plan more room: Settings › Server."
        ),
    }


# ---------------------------------------------------------------- invitations


def _invitation_state(row: Invitation, now: datetime) -> str:
    if row.used_at is not None:
        return "used"
    if row.withdrawn_at is not None:
        return "withdrawn"
    if row.expires_at <= now:
        return "expired"
    return "waiting"


def invitation_view(row: Invitation, used_by: str | None, now: datetime | None = None) -> dict[str, Any]:
    now = now or clock.now()
    return {
        "id": str(row.id),
        "note": row.note if row.used_by is not None or _invitation_state(row, now) == "waiting" else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat(),
        "state": _invitation_state(row, now),
        "used_at": row.used_at.isoformat() if row.used_at else None,
        "used_by": used_by,
        "email": row.email if _invitation_state(row, now) == "waiting" else None,
        "mail": None,  # waiting, sent or failed, when RecallSpring sent it (list_invitations)
    }


def list_invitations(db: Session) -> list[dict[str, Any]]:
    now = clock.now()
    rows = db.execute(
        select(Invitation, User.username)
        .outerjoin(User, User.id == Invitation.used_by)
        .order_by(Invitation.created_at.desc(), Invitation.id)
        .limit(LIST_INVITATIONS)
    ).all()
    sent = {
        m.invitation_id: "sent" if m.sent_at else "failed" if m.failed_at else "waiting"
        for m in db.scalars(
            select(MailMessage).where(
                MailMessage.kind == "invitation", MailMessage.invitation_id.in_([row.id for row, _ in rows])
            )
        )
    }
    return [{**invitation_view(row, name, now), "mail": sent.get(row.id)} for row, name in rows]


def create_invitation(
    db: Session,
    operator: User,
    note: str | None,
    request_id: str | None,
    email: str | None = None,
    asked: bool = False,
) -> tuple[Invitation, str | None]:
    """A new invitation and its code. With ``email`` RecallSpring sends the link itself and the code is None: only
    that mailbox ever sees it, so using it confirms the address. ``asked``: this address asked for an invitation; the
    message then says so, and otherwise that the operator entered it (GDPR Art. 14)."""
    if email is not None:
        mail.require_ready()
        email = mail.check_address(email)
    lock_places(db)
    if stopped := invitations_stopped(db):
        raise ApiError(
            409,
            "invitations_stopped",
            "The learners' disk is 80 % full, so new invitations are stopped. Make room or add a disk first."
            if stopped == "disk_full"
            else "This server has as many accounts (and open invitations) as RS_MAX_ACCOUNTS allows.",
            {"reason": stopped},
        )
    code = new_code()
    row = Invitation(
        code_sha256=digest(code),
        note=(note or "").strip() or None,
        email=email,
        created_by=operator.id,
        expires_at=clock.now() + timedelta(days=INVITATION_DAYS),
    )
    db.add(row)
    db.flush()
    audit(
        db,
        actor_id=operator.id,
        action="invite.created",
        target_type="invitation",
        target_id=row.id,
        details={"expires_at": row.expires_at.isoformat(), "by_email": email is not None},
        request_id=request_id,
    )
    if email is None:
        return row, code
    mail.enqueue(
        db,
        "invitation",
        email,
        "Your invitation to RecallSpring",
        [
            "You are invited to RecallSpring, a study companion that works with your own AI assistant.",
            f"Make your account here:\n{mail.link('/join', 'inv', code)}",
            f"The link works once, for {INVITATION_DAYS} days, and is only for you.",
            "If you did not expect this, ignore it: no account is made unless someone opens the link.",
            _why_invited(asked),
        ],
        invitation_id=row.id,
        expires_at=row.expires_at,
    )
    return row, None


def _why_invited(asked: bool) -> str:
    """Where the address came from, and what happens with it: the person may have no account yet."""
    s = get_settings()
    who = s.operator_name or "the operator of this server"
    source = (
        "You get this because this address asked for an invitation."
        if asked
        else f"You get this because {who} entered your address to invite you."
    )
    age = f" RecallSpring here is for people who are at least {terms.MIN_AGE}." if s.terms_url else ""
    write = f" To object, or to have your address removed, write to {s.operator_contact}." if s.operator_contact else ""
    return f"{source}{age} What is kept, and for how long: {PRIVACY_URL}{write}"


def withdraw_invitation(db: Session, operator: User, invitation_id: uuid.UUID, request_id: str | None) -> Invitation:
    row = db.get(Invitation, invitation_id, with_for_update=True)
    if row is None:
        raise ApiError(404, "not_found", "Invitation not found.")
    if row.used_at is not None:
        raise ApiError(409, "invitation_used", "This invitation was already used; suspend the account instead.")
    if row.withdrawn_at is None:
        row.withdrawn_at, row.email, row.note = clock.now(), None, None
        db.execute(  # not sent yet: it never is
            delete(MailMessage).where(MailMessage.invitation_id == row.id, MailMessage.sent_at.is_(None))
        )
        audit(
            db,
            actor_id=operator.id,
            action="invite.withdrawn",
            target_type="invitation",
            target_id=row.id,
            request_id=request_id,
        )
    return row


def _usable_invitation(db: Session, code: str | None, lock: bool = False) -> Invitation | None:
    if not _plausible(code):
        return None
    assert code is not None
    query = select(Invitation).where(Invitation.code_sha256 == digest(code))
    if lock:
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None or not hmac.compare_digest(row.code_sha256, digest(code)):
        return None
    return row if _invitation_state(row, clock.now()) == "waiting" else None


def invitation_status(db: Session, code: str | None) -> dict[str, Any]:
    """For the join page: whether the link can be used, and what it asks about the e-mail address."""
    row = _usable_invitation(db, code)
    if row is None:
        return {"valid": False, "email": "none", "address": None}
    return {"valid": True, **addresses.join_needs(row)}


def open_invitation(db: Session, code: str | None) -> Invitation:
    """The invitation a code belongs to, locked, or 403."""
    row = _usable_invitation(db, code, lock=True)
    if row is None:
        raise ApiError(
            403,
            "invitation_invalid",
            "This invitation cannot be used: it was already used, it expired, or it was withdrawn. Ask the person "
            "who sent it for a new one.",
        )
    return row


@dataclass(frozen=True)
class NewAccount:
    """What the learner chose on the page. ``terms``: the version of the terms of use they accepted (terms.py)."""

    username: str
    password: str
    timezone: str
    terms: int | None = None


def check_name(db: Session, new: NewAccount) -> None:
    timezones.check(new.timezone)
    if db.scalar(select(User.id).where(User.username == fold_username(new.username))):
        raise ApiError(409, "username_taken", "This sign-in name is taken. Choose another one.")


def make_learner(db: Session, new: NewAccount, email: str | None, via: str, details: dict[str, Any]) -> User:
    """The account itself, for an invitation and for signing up alike. The caller holds ``lock_places`` and has
    checked that there is room."""
    check_name(db, new)
    if email and addresses.in_use(db, email):
        raise ApiError(409, "email_in_use", "This address already has an account here. Sign in to it instead.")
    now = clock.now()
    user = User(
        username=fold_username(new.username),  # stored in small letters (ADR-016 §10)
        password_hash=hash_password(new.password),
        timezone=new.timezone,
        role="learner",
        email=email,
        email_confirmed_at=now if email else None,
        joined_by=via,
        terms_version=new.terms,
        terms_accepted_at=now if new.terms else None,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:  # someone confirmed the same address in Settings this very moment
        db.rollback()
        raise ApiError(
            409, "email_in_use", "This address already has an account here. Sign in to it instead."
        ) from None
    accepted = {"terms_version": new.terms} if new.terms else {}
    audit(
        db,
        actor_id=user.id,
        action="user.created",
        target_type="user",
        target_id=user.id,
        details={"via": via, **details, "timezone": new.timezone, **accepted},
    )
    return user


def join(db: Session, code: str, new: NewAccount, email_code: str | None = None) -> User:
    """Make the account an invitation is for (single use: the row is locked, so two tabs make only one account).
    Where the server needs a confirmed address, ``email_code`` is the code sent to it (addresses.py)."""
    row = open_invitation(db, code)
    lock_places(db)
    limit = get_settings().max_accounts
    if limit is not None and _account_count(db) >= limit:
        raise ApiError(409, "server_full", "This RecallSpring has no room for another account right now.")
    check_name(db, new)  # before the code from the message is used
    email = addresses.joined_address(db, row, email_code)
    user = make_learner(db, new, email, "invitation", {"invitation_id": str(row.id)})
    row.used_at, row.used_by, row.email = clock.now(), user.id, None
    audit(
        db,
        actor_id=user.id,
        action="invite.used",
        target_type="invitation",
        target_id=row.id,
        details={"user_id": str(user.id)},
    )
    return user


# ---------------------------------------------------------------- accounts


def list_accounts(db: Session) -> list[dict[str, Any]]:
    """Each account with the same space total the learner sees in Your space (ADR-016 §3): fine for the hundreds of
    accounts of one server; a stored running total comes with Cloud (see docs/10)."""
    allowance = space.allowance()
    invited = dict(db.execute(select(Invitation.used_by, Invitation.note).where(Invitation.used_by.isnot(None))).all())
    users = db.scalars(select(User).where(User.deleted_at.is_(None)).order_by(User.created_at, User.id)).all()
    empty = _empty_unused(db)
    used = {u.id: space.usage(db, u)["used_bytes"] for u in users}
    second = set(db.scalars(select(SecondStep.user_id)))
    removals = {r.user_id: r for r in db.scalars(select(SecondStepRemoval).where(second_step.REMOVAL_WAITS))}
    suspended = {s.user_id: s for s in db.scalars(select(Suspension).where(Suspension.ended_at.is_(None)))}
    return [
        {
            "id": str(u.id),
            "username": u.username,
            "operator": is_operator(u),
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_active_at": u.last_active_at.isoformat() if u.last_active_at else None,
            "bytes": used.get(u.id, 0),
            "near_limit": used.get(u.id, 0) >= allowance * NEAR_LIMIT,
            "suspended_at": u.suspended_at.isoformat() if u.suspended_at else None,
            "suspension": _suspension(suspended.get(u.id)) if u.suspended_at else None,
            "invited": u.id in invited,
            "invitation_note": invited.get(u.id),
            "joined_by": u.joined_by,
            "empty_unused": u.id in empty,
            "second_step": u.id in second,
            "second_step_removal_at": removals[u.id].due_at.isoformat() if u.id in removals else None,
        }
        for u in users
    ]


def _suspension(row: Suspension | None) -> dict[str, Any] | None:
    """What the operator wrote; None for an account suspended before a reason was needed (migration 0082)."""
    if row is None:
        return None
    return {
        "ground": row.ground,
        "reason": row.reason,
        "closed": row.closed,
        "delete_at": row.delete_at.isoformat() if row.delete_at else None,
    }


def _empty_unused(db: Session) -> set[uuid.UUID]:
    """Learners' accounts with no course, material or note, unused for 60 days. Only marked: the operator decides."""
    before = clock.now() - EMPTY_AFTER
    return set(
        db.scalars(
            select(User.id).where(
                User.role == "learner",
                func.coalesce(User.last_active_at, User.created_at) < before,
                *(~exists().where(model.user_id == User.id) for model in (Course, Source, Note)),
            )
        )
    )


def learner(db: Session, operator: User, user_id: uuid.UUID, doing: str) -> User:
    """A learner's account, locked, for something the operator does to it; never the operator's own."""
    user = db.get(User, user_id, with_for_update=True)
    if user is None:
        raise ApiError(404, "not_found", "Account not found.")
    if user.id == operator.id or is_operator(user):
        raise ApiError(
            409,
            "operator_account",
            f"The operator's own account cannot be {doing} here. On the server, use recallspring reset-password "
            "or remove-second-step.",
        )
    return user


def end_sessions(db: Session, user_id: uuid.UUID, now: datetime) -> int:
    query = update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    return db.execute(query.values(revoked_at=now)).rowcount or 0


def withdraw_sign_in_links(db: Session, user_id: uuid.UUID, now: datetime) -> None:
    db.execute(
        update(SignInLink)
        .where(SignInLink.user_id == user_id, SignInLink.used_at.is_(None), SignInLink.withdrawn_at.is_(None))
        .values(withdrawn_at=now)
    )


def shut_out(db: Session, user_id: uuid.UUID, now: datetime) -> tuple[int, int]:
    """End every way into the account: sessions, connector tokens and sign-in links. Returns (sessions, tokens)."""
    sessions = end_sessions(db, user_id, now)
    tokens = (
        db.execute(
            update(ConnectorToken)
            .where(ConnectorToken.user_id == user_id, ConnectorToken.revoked_at.is_(None))
            .values(revoked_at=now)
        ).rowcount
        or 0
    )
    withdraw_sign_in_links(db, user_id, now)
    second_step.stop_removal(db, user_id, now)  # a learner who is shut out could not stop it from inside
    oauth.end_grants(db, user_id, "account_closed")
    return sessions, tokens


# ---------------------------------------------------------------- deleting an account (ADR-016 §2)


def typed_name_matches(user: User, typed: str) -> None:
    if " ".join(typed.split()).casefold() != user.username.casefold():
        raise ApiError(422, "confirm_mismatch", f"Type {user.username} to delete this account.")


def mark_for_removal(db: Session, user: User, actor: User | None, request_id: str | None, **details: object) -> None:
    """Nobody gets in any more; the worker removes everything within minutes (services/purge.py ``run_due``). No
    ``actor``: the operator planned it 14 days before (services/suspension.py)."""
    now = clock.now()
    user.deleted_at = now
    sessions, tokens = shut_out(db, user.id, now)
    audit(
        db,
        actor_id=actor.id if actor else None,
        action="account.deleted",
        target_type="user",
        target_id=user.id,
        details={
            "by": "self" if actor is not None and actor.id == user.id else "operator",
            "sessions": sessions,
            "connector_tokens": tokens,
            **details,
        },
        request_id=request_id,
    )
    removed.record("account_deleted", "users", [(user.id, user.id)])


def delete_own_account(db: Session, user: User, typed: str, request_id: str | None) -> None:
    """Delete my account: the learner types their sign-in name (and confirmed it is them just before)."""
    user = db.get(User, user.id, with_for_update=True) or user
    typed_name_matches(user, typed)
    if is_operator(user):
        others = db.scalar(
            select(func.count(User.id)).where(User.role == "operator", User.id != user.id, User.deleted_at.is_(None))
        )
        if not others:
            raise ApiError(
                409,
                "operator_account",
                "The operator's account runs this server and cannot be deleted here. Its data goes with the "
                "server itself.",
            )
    mark_for_removal(db, user, user, request_id)
    addresses.tell(db, user, "deleted_by_you")


def delete_account(
    db: Session,
    operator: User,
    user_id: uuid.UUID,
    typed: str,
    why: str,
    reason: str | None,
    request_id: str | None,
) -> None:
    """The operator deletes a learner's account at once (typed sign-in name, the operator confirmed it is them):
    because the learner ``asked``, or because the ``law`` or somebody's ``safety`` does not let it wait the usual 14
    days (suspension.plan_deletion). Then the learner is told the ``reason``."""
    user = learner(db, operator, user_id, "deleted")
    if user.deleted_at is not None:
        raise ApiError(404, "not_found", "Account not found.")
    typed_name_matches(user, typed)
    if why != "asked" and not reason:
        raise ApiError(422, "reason_needed", "Say why it cannot wait: the learner reads it.")
    mark_for_removal(db, user, operator, request_id, why=why)
    addresses.tell(db, user, "deleted_by_operator", reason if why != "asked" else None)


# ---------------------------------------------------------------- getting back in


def create_sign_in_link(
    db: Session, operator: User, user_id: uuid.UUID, checked: str, request_id: str | None
) -> tuple[SignInLink, str]:
    """A link that lets its holder choose the account's password. The learner is told (account_notices.py) and can
    cancel it; ``checked`` is how the operator says they know the request came from the learner."""
    user = learner(db, operator, user_id, "given a sign-in link")
    if user.suspended_at is not None:
        raise ApiError(409, "account_suspended", "Resume this account before you make a sign-in link for it.")
    now = clock.now()
    withdraw_sign_in_links(db, user.id, now)
    code = new_code()
    row = SignInLink(
        user_id=user.id,
        code_sha256=digest(code),
        created_by=operator.id,
        expires_at=now + timedelta(hours=SIGN_IN_LINK_HOURS),
    )
    db.add(row)
    db.flush()
    audit(
        db,
        actor_id=operator.id,
        action="account.sign_in_link_created",
        target_type="user",
        target_id=user.id,
        details={"link_id": str(row.id), "expires_at": row.expires_at.isoformat(), "checked": checked},
        request_id=request_id,
    )
    account_notices.add(db, user.id, account_notices.LINK, link_id=row.id, checked=checked)
    how = account_notices.CHECKED[checked]
    addresses.tell_sign_in_link(db, user, row, f"They say they checked that it was you {how}.")
    return row, code


def _usable_sign_in_link(db: Session, code: str | None, lock: bool = False) -> SignInLink | None:
    if not _plausible(code):
        return None
    assert code is not None
    query = select(SignInLink).where(SignInLink.code_sha256 == digest(code))
    if lock:
        query = query.with_for_update()
    row = db.scalar(query)
    if row is None or row.used_at is not None or row.withdrawn_at is not None or row.expires_at <= clock.now():
        return None
    return row


def sign_in_link_user(db: Session, code: str | None) -> User | None:
    """The account a usable sign-in link is for (the page greets them by name), or None."""
    row = _usable_sign_in_link(db, code)
    return db.get(User, row.user_id) if row else None


def use_sign_in_link(
    db: Session, code: str, new_password: str, prove: Callable[[User], str | None]
) -> tuple[User, str | None]:
    """Set the new password once; every session of the account ends, and so does every assistant's sign-in
    (OAuth). Passkeys and connector tokens stay. ``prove`` checks the second step of an account that has it on and
    refuses without one: the link is then still unused. Returns the account and what ``prove`` accepted."""
    row = _usable_sign_in_link(db, code, lock=True)
    user = db.get(User, row.user_id, with_for_update=True) if row else None
    if row is None or user is None or user.suspended_at is not None:
        raise ApiError(
            403,
            "sign_in_link_invalid",
            "This sign-in link cannot be used: it was already used, it expired, or it was replaced. Ask the "
            "operator of this RecallSpring for a new one.",
        )
    second = prove(user)
    now = clock.now()
    user.password_hash = hash_password(new_password)
    user.password_changed_at = now
    signed_out = end_sessions(db, user.id, now)
    oauth.end_grants(db, user.id, "password_changed")  # assistants that signed in sign in again; tokens stay
    row.used_at = now
    addresses.end_password_links(db, user.id, now)
    account_notices.link_used(db, row.id)
    audit(
        db,
        actor_id=user.id,
        action="auth.password_reset_by_link",
        target_type="user",
        target_id=user.id,
        details={"link_id": str(row.id), "signed_out": signed_out},
    )
    addresses.tell(db, user, "password_by_link")
    return user, second


# ---------------------------------------------------------------- last active


def touch(user: User) -> None:
    """Record that the account is in use, at most every 15 minutes, in its own short transaction (a failed request
    still counts as activity, and a read-only request needs no commit of its own)."""
    now = clock.now()
    if user.last_active_at is not None and now - user.last_active_at < TOUCH_EVERY:
        return
    try:
        with new_session() as db:
            db.execute(
                update(User)
                .where(User.id == user.id)
                .where((User.last_active_at.is_(None)) | (User.last_active_at < now - TOUCH_EVERY))
                .values(last_active_at=now)
            )
            db.commit()
    except Exception:  # never fail a request over this
        log.warning("could not record last activity", exc_info=True)
        return
    set_committed_value(user, "last_active_at", now)  # not a change of the request's own session
