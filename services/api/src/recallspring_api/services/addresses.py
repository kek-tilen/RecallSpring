"""A learner's e-mail address (ADR-016 §1, 2026-12-18): confirmed before it counts, told about when it changes.

**Confirming:** six digits sent to the address, typed into the page within 30 minutes, 5 tries. On a server for many
learners that sends e-mail, a new account needs a confirmed address; an invitation RecallSpring sent by e-mail has
already confirmed it. Nothing on the way says whether an address already has an account: the answer is the same, and
only the owner of the mailbox learns it, from the message.

**Changing or removing** it needs the password or a passkey again (5 minutes). The old address is told and can undo
it for 7 days from the message, without signing in: that stops someone who got into the account from taking it over
quietly. Undoing signs the account out everywhere.

It also works for someone who broke into the old mailbox, perhaps the very reason the address was changed. So an
address that was put back gets notices again but no link for a new password (new_password.py) until someone signed in,
with the password or a passkey, says it is theirs (``keep``) or confirms another one. Waiting does not help. The same
holds after the operator resumed an account somebody else got into (suspension.py).

**Notices** go to the confirmed address when the password, a passkey or the address changes, and when the operator
makes a sign-in link (which can be cancelled from the message), suspends or deletes the account, and when two-step
sign-in changes, a recovery code is used or somebody with the password types wrong codes. When the operator starts
taking the second step off (second_step_removal.py), the message has a link that stops it. No address is ever written
to the audit or a log.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..errors import ApiError
from ..models import AuthSession, Invitation, MailCode, SecondStepRemoval, SignInLink, SignUp, User
from . import account_notices, mail
from .events import audit

CODE_MINUTES = 30
MAX_TRIES = 5
PER_ADDRESS = ((3, timedelta(hours=1)), (8, timedelta(days=1)))
PER_OWNER = ((6, timedelta(hours=1)), (12, timedelta(days=1)))  # one account, invitation or sign-up, any addresses
UNDO_DAYS = 7


def _digest(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


def _digits_digest(row_id: uuid.UUID, code: str) -> str:
    return _digest(f"{row_id}:{code.strip()}")


def in_use(db: Session, email: str, but: uuid.UUID | None = None) -> bool:
    query = select(User.id).where(func.lower(User.email) == email.lower())
    if but is not None:
        query = query.where(User.id != but)
    return db.scalar(query.limit(1)) is not None


def end_password_links(db: Session, user_id: uuid.UUID, now: datetime) -> None:
    """Links by e-mail that could set a new password stop working: the password or the address changed."""
    db.execute(
        update(MailCode)
        .where(MailCode.user_id == user_id, MailCode.purpose == "new_password", MailCode.used_at.is_(None))
        .values(used_at=now)
    )


# ---------------------------------------------------------------- six digits to an address


Owner = User | Invitation | SignUp  # whose code it is: an account, or someone about to make one


def _mine(owner: Owner) -> Any:
    if isinstance(owner, User):
        return MailCode.user_id == owner.id
    return (MailCode.invitation_id if isinstance(owner, Invitation) else MailCode.sign_up_id) == owner.id


def _not_too_many(db: Session, email: str, mine: Any) -> None:
    now = clock.now()
    typed = MailCode.purpose.in_(("join", "confirm"))
    for who, limits in ((func.lower(MailCode.email) == email.lower(), PER_ADDRESS), (mine, PER_OWNER)):
        for limit, span in limits:
            n = db.scalar(select(func.count(MailCode.id)).where(who, typed, MailCode.created_at > now - span)) or 0
            if n >= limit:
                raise ApiError(429, "too_many_codes", "Several codes were already sent. Wait a while, then try again.")


def _send_code(db: Session, purpose: str, email: str, owner: Owner) -> None:
    mine, now = _mine(owner), clock.now()
    user_id = owner.id if isinstance(owner, User) else None
    invitation_id = owner.id if isinstance(owner, Invitation) else None
    start = f"{mail.SIGN_UP}_" if isinstance(owner, SignUp) else ""  # these have a share of the day's messages
    _not_too_many(db, email, mine)
    db.execute(
        update(MailCode).where(mine, MailCode.purpose == purpose, MailCode.used_at.is_(None)).values(used_at=now)
    )
    row = MailCode(
        id=uuid.uuid4(),
        purpose=purpose,
        user_id=user_id,
        invitation_id=invitation_id,
        sign_up_id=owner.id if isinstance(owner, SignUp) else None,
        email=email,
        created_at=now,
        expires_at=now + timedelta(minutes=CODE_MINUTES),
    )
    if in_use(db, email, user_id):
        # The page says the same as always; only this mailbox learns that the address is taken. No code can fit.
        row.code_sha256 = _digest(secrets.token_urlsafe(32))
        mail.enqueue(
            db,
            f"{start}address_in_use",
            email,
            "This address already has a RecallSpring account",
            [
                "Someone, perhaps you, tried to use this address for another RecallSpring account. It already belongs "
                "to one here, so nothing was changed.",
                f"If it was you, sign in to that account: {get_settings().remote_url}/login",
                "If it was not you, you do not need to do anything.",
            ],
            expires_at=row.expires_at,
        )
    else:
        code = f"{secrets.randbelow(10**6):06d}"
        row.code_sha256 = _digits_digest(row.id, code)
        mail.enqueue(
            db,
            f"{start}code",
            email,
            "Your RecallSpring code",  # without the digits: subjects show on locked phones
            [
                f"Your code is {code}",
                f"Type it into RecallSpring within {CODE_MINUTES} minutes to confirm this address.",
                "If you did not ask for it, ignore this message. Do not give the code to anyone.",
            ],
            user_id=user_id,
            invitation_id=invitation_id,
            expires_at=row.expires_at,
        )
    db.add(row)
    db.flush()


def _check_code(db: Session, purpose: str, code: str, owner: Owner) -> MailCode:
    """The open code of this account, invitation or sign-up, if ``code`` fits. A wrong try is counted and
    committed before it is refused, so it counts whatever the caller does next."""
    row = db.scalar(
        select(MailCode)
        .where(_mine(owner), MailCode.purpose == purpose, MailCode.used_at.is_(None))
        .order_by(MailCode.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    expired = ApiError(403, "mail_code_expired", "This code no longer works. Send a new one.")
    if row is None or row.expires_at <= clock.now() or row.attempts >= MAX_TRIES:
        raise expired
    if not hmac.compare_digest(row.code_sha256, _digits_digest(row.id, "".join(code.split()))):
        row.attempts += 1
        left = MAX_TRIES - row.attempts
        db.commit()
        if left <= 0:
            raise expired
        raise ApiError(403, "mail_code_wrong", "That is not the code from the message. Check it and try again.")
    return row


# ---------------------------------------------------------------- joining with an invitation


def join_needs(invitation: Invitation) -> dict[str, Any]:
    """What the join page asks: ``known`` (the invitation came by e-mail, so the address is confirmed), ``code``
    (type an address, then the code sent to it) or ``none``."""
    if invitation.email:
        return {"email": "known", "address": invitation.email}
    return {"email": "code" if mail.required() else "none", "address": None}


def start_join(db: Session, invitation: Invitation, raw: str) -> None:
    mail.require_ready()
    if invitation.email:
        raise ApiError(409, "address_known", "This invitation was sent to your address, so it is already confirmed.")
    _send_code(db, "join", mail.check_address(raw), invitation)


def joined_address(db: Session, invitation: Invitation, code: str | None) -> str | None:
    """The confirmed address of the account about to be made, or None where none is needed."""
    needs = join_needs(invitation)
    if needs["email"] == "none":
        return None
    if needs["email"] == "known":
        email = str(needs["address"])
    else:
        if not code:
            raise ApiError(422, "mail_code_needed", "Confirm your email address first.")
        row = _check_code(db, "join", code, invitation)
        row.used_at = clock.now()
        email = row.email
    return email


# ---------------------------------------------------------------- signing up without an invitation (sign_up.py)


def start_sign_up(db: Session, sign_up: SignUp, email: str) -> None:
    _send_code(db, "join", email, sign_up)


def sign_up_address(db: Session, sign_up: SignUp, code: str) -> str:
    """The confirmed address of the account about to be made. The code is used up."""
    row = _check_code(db, "join", code, sign_up)
    row.used_at = clock.now()
    return row.email


# ---------------------------------------------------------------- in Settings › Sign-in


def view(db: Session, user: User) -> dict[str, Any]:
    pending = db.scalar(
        select(MailCode)
        .where(
            MailCode.user_id == user.id,
            MailCode.purpose == "confirm",
            MailCode.used_at.is_(None),
            MailCode.expires_at > clock.now(),
            MailCode.attempts < MAX_TRIES,
        )
        .order_by(MailCode.created_at.desc())
        .limit(1)
    )
    return {
        "offered": mail.ready(),
        "required": mail.required(),
        "address": user.email,
        "confirmed_at": user.email_confirmed_at.isoformat() if user.email_confirmed_at else None,
        "pending": {"address": pending.email, "expires_at": pending.expires_at.isoformat()} if pending else None,
        "put_back": user.email is not None and user.email_put_back_at is not None,
    }


def _locked(db: Session, user: User) -> User:
    row = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise ApiError(404, "not_found", "Not found.")
    return row


def start_change(db: Session, user: User, raw: str) -> None:
    mail.require_ready()
    email = mail.check_address(raw)
    if user.email and user.email.lower() == email.lower():
        raise ApiError(409, "email_same", "This is already your confirmed address.")
    _send_code(db, "confirm", email, user)


def confirm_change(db: Session, user: User, code: str, request_id: str | None) -> None:
    user = _locked(db, user)
    row = _check_code(db, "confirm", code, user)
    old, now = user.email, clock.now()
    row.used_at = now
    user.email, user.email_confirmed_at, user.email_put_back_at = row.email, now, None
    try:
        db.flush()
    except IntegrityError:  # another account confirmed it a moment ago
        db.rollback()
        raise ApiError(409, "email_in_use", "This address already has an account here.") from None
    end_password_links(db, user.id, now)
    account_notices.address_settled(db, user.id)
    audit(
        db,
        actor_id=user.id,
        action="auth.email_changed",
        target_type="user",
        target_id=user.id,
        details={"first": old is None},
        request_id=request_id,
    )
    if old:
        _tell_old_address(db, user, old, "was changed to another one")


def keep(db: Session, user: User, request_id: str | None) -> None:
    """Someone who is signed in and confirmed says that the address put back from a message is theirs."""
    user = _locked(db, user)
    if user.email is None or user.email_put_back_at is None:
        return
    user.email_put_back_at, user.email_confirmed_at = None, clock.now()
    account_notices.address_settled(db, user.id)
    audit(
        db,
        actor_id=user.id,
        action="auth.email_kept",
        target_type="user",
        target_id=user.id,
        request_id=request_id,
    )


def remove(db: Session, user: User, request_id: str | None) -> None:
    user = _locked(db, user)
    if mail.required():
        raise ApiError(409, "email_required", "An account here needs a confirmed address. You can change it instead.")
    if user.email is None:
        return
    old, user.email, user.email_confirmed_at, user.email_put_back_at = user.email, None, None, None
    end_password_links(db, user.id, clock.now())
    account_notices.address_settled(db, user.id)
    audit(
        db,
        actor_id=user.id,
        action="auth.email_removed",
        target_type="user",
        target_id=user.id,
        request_id=request_id,
    )
    _tell_old_address(db, user, old, "was removed")


# ---------------------------------------------------------------- links in messages (no sign-in needed)


def _link_code(
    db: Session,
    purpose: str,
    user: User,
    email: str,
    life: timedelta,
    link: SignInLink | None = None,
    removal: SecondStepRemoval | None = None,
) -> str:
    code, now = secrets.token_urlsafe(24), clock.now()
    db.add(
        MailCode(
            purpose=purpose,
            user_id=user.id,
            link_id=link.id if link else None,
            removal_id=removal.id if removal else None,
            email=email,
            code_sha256=_digest(code),
            created_at=now,
            expires_at=now + life,
        )
    )
    return mail.link("/from-email", "code", code)


def _tell_old_address(db: Session, user: User, old: str, what: str) -> None:
    if not mail.ready():
        return
    url = _link_code(db, "undo", user, old, timedelta(days=UNDO_DAYS))
    mail.enqueue(
        db,
        "email_changed",
        old,
        "Your RecallSpring address was changed",
        [
            f"The email address of the RecallSpring account {user.username} {what}. This address no longer gets its "
            "messages.",
            "If it was you, you do not need to do anything.",
            f"If it was not you, put this address back within {UNDO_DAYS} days. Everyone is then signed out of the "
            f"account:\n{url}",
        ],
        user_id=user.id,
        notice=True,
    )


def _usable_link(db: Session, code: str, lock: bool = False) -> tuple[MailCode, User] | None:
    if not code or len(code) > 64:
        return None
    query = select(MailCode).where(
        MailCode.code_sha256 == _digest(code),
        MailCode.purpose.in_(("undo", "cancel_link", "cancel_removal")),
        MailCode.used_at.is_(None),
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None or row.expires_at <= clock.now() or row.user_id is None:
        return None
    user = db.get(User, row.user_id, with_for_update=lock)
    if user is None or user.deleted_at is not None:
        return None
    return row, user


def link_view(db: Session, code: str) -> dict[str, Any]:
    found = _usable_link(db, code)
    if found is None:
        return {"valid": False, "purpose": None, "username": None, "address": None}
    row, user = found
    return {
        "valid": True,
        "purpose": row.purpose,
        "username": user.username,
        "address": row.email if row.purpose == "undo" else None,
    }


def use_link(db: Session, code: str) -> dict[str, Any]:
    """Do what the message offered. ``done`` is false when it was too late (the sign-in link was already used, the
    second step is already off); ``cancelled`` is true when this is what stopped it."""
    found = _usable_link(db, code, lock=True)
    if found is None:
        raise ApiError(403, "mail_link_invalid", "This link no longer works: it was used or it expired.")
    row, user = found
    now = clock.now()
    row.used_at = now
    if row.purpose == "cancel_removal":
        outcome = account_notices.stop_removal(db, user, row.removal_id, "email", None)
        return {"purpose": row.purpose, "done": outcome != "done", "cancelled": outcome == "stopped"}
    if row.purpose == "cancel_link":
        link = db.get(SignInLink, row.link_id, with_for_update=True) if row.link_id else None
        if link is None or link.used_at is not None:
            return {"purpose": row.purpose, "done": False, "cancelled": False}
        cancelled = link.withdrawn_at is None and link.expires_at > now
        if cancelled:
            link.withdrawn_at = now
            audit(
                db,
                actor_id=user.id,
                action="auth.sign_in_link_cancelled",
                target_type="user",
                target_id=user.id,
                details={"link_id": str(link.id), "via": "email"},
            )
        return {"purpose": row.purpose, "done": True, "cancelled": cancelled}

    if in_use(db, row.email, user.id):
        raise ApiError(409, "email_in_use", "This address belongs to another account here now. Write to the operator.")
    newer = user.email
    user.email, user.email_confirmed_at, user.email_put_back_at = row.email, now, now
    account_notices.address_settled(db, user.id)
    account_notices.add(db, user.id, account_notices.PUT_BACK)
    # Every open code and undo of this account ends here: whoever changed the address cannot change it back.
    db.execute(update(MailCode).where(MailCode.user_id == user.id, MailCode.used_at.is_(None)).values(used_at=now))
    signed_out = (
        db.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now)
        ).rowcount
        or 0
    )
    audit(
        db,
        actor_id=user.id,
        action="auth.email_undone",
        target_type="user",
        target_id=user.id,
        details={"signed_out": signed_out},
    )
    if newer and newer.lower() != row.email.lower():
        mail.enqueue(
            db,
            "email_undone",
            newer,
            "Your address was taken off a RecallSpring account",
            [
                f"The earlier address of the RecallSpring account {user.username} was put back from a message sent to "
                "it, so this address no longer gets the account's messages. Everyone was signed out of the account.",
                "If you did not expect this, someone may be reading the earlier mailbox. They cannot sign in with it: "
                "sign in with your password or a passkey and change the address again, or write to the operator.",
            ],
            user_id=user.id,
            notice=True,
        )
    return {"purpose": row.purpose, "done": True, "cancelled": False}


# ---------------------------------------------------------------- notices to the confirmed address

NOT_YOU = (
    "If it was not you, sign in, change your password in Settings › Account & system › Sign-in, remove passkeys and "
    "connections you do not know, and write to the operator."
)
NOTICES: dict[str, tuple[str, str, str]] = {  # kind: (subject, what happened, what to do)
    "password_changed": (
        "Your RecallSpring password was changed",
        "The password of your RecallSpring account {name} was changed. Every other browser was signed out.",
        NOT_YOU,
    ),
    "password_by_link": (
        "Your RecallSpring password was set with a link",
        "A new password was set for your RecallSpring account {name} with a sign-in link from the operator. Everyone "
        "else was signed out.",
        NOT_YOU,
    ),
    "password_by_email": (
        "Your RecallSpring password was changed",
        "A new password was set for your RecallSpring account {name} with the link sent to this address. Everyone else "
        "was signed out.",
        "If it was not you, someone can read this mailbox: change its password first, then ask for another link on the "
        "sign-in page, remove passkeys and connections you do not know, and write to the operator.",
    ),
    "password_on_server": (
        "Your RecallSpring password was reset",
        "The operator reset the password of your RecallSpring account {name} on the server. Everyone was signed out.",
        "If you did not ask for it, write to the operator.",
    ),
    "passkey_added": (
        "A passkey was added to your RecallSpring account",
        "A passkey was added to your RecallSpring account {name}. Whoever has it can sign in.",
        NOT_YOU,
    ),
    "passkey_removed": (
        "A passkey was removed from your RecallSpring account",
        "A passkey was removed from your RecallSpring account {name}.",
        NOT_YOU,
    ),
    "second_step_on": (
        "Two-step sign-in is on for your RecallSpring account",
        "Two-step sign-in was turned on for your RecallSpring account {name}. A password alone no longer opens it. "
        "Every other browser was signed out.",
        "If it was not you, someone knows your password: write to the operator at once.",
    ),
    "second_step_off": (
        "Two-step sign-in is off for your RecallSpring account",
        "Two-step sign-in was turned off for your RecallSpring account {name}. A password alone opens it again.",
        NOT_YOU,
    ),
    "second_step_app": (
        "The authenticator app of your RecallSpring account changed",
        "An authenticator app was added to your RecallSpring account {name}, replaced or removed. Codes from the one "
        "before no longer work.",
        NOT_YOU,
    ),
    "second_step_codes": (
        "New recovery codes for your RecallSpring account",
        "New recovery codes were made for your RecallSpring account {name}. The ones before no longer work.",
        NOT_YOU,
    ),
    "second_step_used": (
        "A recovery code was used for your RecallSpring account",
        "A recovery code stood in for the second step of your RecallSpring account {name}. It does not work again.",
        "If it was not you, someone has your password and your recovery codes: sign in, change your password and make "
        "new codes in Settings › Account & system › Sign-in, and write to the operator.",
    ),
    "second_step_guess": (
        "Wrong sign-in codes for your RecallSpring account",
        "Someone gave the right password of your RecallSpring account {name} and then typed wrong codes of the second "
        "step several times. They did not get in.",
        "If it was not you, they know your password: sign in and change it in Settings › Account & system › Sign-in. "
        "If it was you, check that your phone sets its time automatically.",
    ),
    "second_step_removed": (
        "Two-step sign-in is off for your RecallSpring account",
        "The operator turned off two-step sign-in for your RecallSpring account {name}. Everyone was signed out, and "
        "your password alone opens it now.",
        "Sign in, look through what else opens your account in Settings › Account & system › Sign-in, and turn "
        "two-step sign-in on again. If you did not expect this, change your password too and write to the operator.",
    ),
    "export_made": (
        "A copy of your RecallSpring data was made",
        "Somebody signed in to your RecallSpring account {name} and confirmed it with the password or a passkey to "
        "make an export: a copy of your data to download or to send to your cloud folder. It is kept for 24 hours.",
        "If it was you, you do not need to do anything. " + NOT_YOU,
    ),
    "export_made_suspended": (  # they cannot change anything themselves
        "A copy of your RecallSpring data was made",
        "Somebody signed in to your suspended RecallSpring account {name} and confirmed it with the password or a "
        "passkey to make an export: a copy of your data to download. It is kept for 24 hours.",
        "If it was you, you do not need to do anything. If it was not you, write to the operator at once.",
    ),
    "resumed": (
        "Your RecallSpring account works again",
        "The operator resumed your RecallSpring account {name}. Everything works again.",
        "Connect your assistants again if you use them.",
    ),
    "resumed_new_password": (
        "Your RecallSpring account works again",
        "The operator resumed your RecallSpring account {name}. Your earlier password and your passkeys no longer open "
        "it, because somebody else may have had them.",
        "The operator gives you a link to choose a new password. Then look through what else opens your account in "
        "Settings › Account & system › Sign-in, and confirm your email address there.",
    ),
    "deleted_by_you": (
        "Your RecallSpring account is being deleted",
        "Your RecallSpring account {name} was deleted as you asked. Everything in it is removed within 24 hours.",
        "If it was not you, write to the operator at once.",
    ),
    "deleted_by_operator": (
        "Your RecallSpring account is being deleted",
        "The operator deleted your RecallSpring account {name}. Everything in it is removed within 24 hours.",
        "Write to the operator at once if this is a mistake.",
    ),
}


def tell(db: Session, user: User, kind: str, why: str | None = None) -> None:
    """Queue a notice to the account's confirmed address, if it has one. Never refuses what it is about."""
    if not user.email or not mail.ready():
        return
    subject, what, then = NOTICES[kind]
    gone = kind.startswith("deleted_")  # the account's rows go within minutes; its last message must not go with them
    mail.enqueue(
        db,
        kind,
        user.email,
        subject,
        [what.format(name=user.username), *([f"Why: {why}"] if why else []), then],
        user_id=None if gone else user.id,
        expires_at=clock.now() + timedelta(days=1) if gone else None,
        notice=True,
    )


def tell_sign_in_link(db: Session, user: User, link: SignInLink, checked: str) -> None:
    """The operator made a sign-in link: the learner can stop it from the message, also when signed out."""
    if not user.email or not mail.ready():
        return
    life = link.expires_at - clock.now()
    url = _link_code(db, "cancel_link", user, user.email, life, link)
    mail.enqueue(
        db,
        "sign_in_link_made",
        user.email,
        "A link can set a new password for your RecallSpring account",
        [
            f"The operator made a link that sets a new password for your RecallSpring account {user.username}. "
            f"It works once, for {round(life.total_seconds() / 3600)} hours. {checked}",
            "If you asked for it, you do not need to do anything; the operator gives you the link.",
            f"If you did not ask for it, cancel it here:\n{url}",
        ],
        user_id=user.id,
        expires_at=link.expires_at,
        notice=True,
    )


def tell_removal(db: Session, user: User, removal: SecondStepRemoval, checked: str) -> None:
    """The operator started taking the second step off: whoever reads this mailbox can stop it."""
    if not user.email or not mail.ready():
        return
    life = removal.due_at - clock.now()
    # A day longer than it waits, so a late click learns that it already happened.
    url = _link_code(db, "cancel_removal", user, user.email, life + timedelta(days=1), removal=removal)
    mail.enqueue(
        db,
        "second_step_removal",
        user.email,
        "Two-step sign-in of your RecallSpring account will be turned off",
        [
            f"The operator is turning off two-step sign-in for your RecallSpring account {user.username}, because they "
            f"were told that its app, passkeys and recovery codes are lost. {checked}",
            f"It happens in {round(life.total_seconds() / 3600)} hours. Then your password alone opens your account, "
            "and everyone is signed out of it.",
            "If you asked for it, you do not need to do anything.",
            f"If you did not ask for it, or you found a recovery code, stop it here:\n{url}",
        ],
        user_id=user.id,
        expires_at=removal.due_at,
        notice=True,
    )


def attention_item(user: User) -> dict[str, Any] | None:
    """Today: an account made before addresses were needed has none yet."""
    if user.email is not None or not mail.required():
        return None
    return {
        "kind": "email",
        "id": "email",
        "course_id": None,
        "title": "Add your email address",
        "text": "RecallSpring then tells you when someone changes how your account is signed in to.",
    }
