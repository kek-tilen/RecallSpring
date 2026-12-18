"""Two-step sign-in (ADR-016 §1, 2026-12-18): a password, or a link that can set one, is not enough by itself.

**What counts as the second step:** a code from an authenticator app (totp.py), a passkey, or one of ten recovery
codes. A passkey alone signs in as before: it already joins a device with its PIN or fingerprint. So an account needs
an app **or** a passkey to turn it on, not both.

**Turning it on** takes three steps in one signed-in browser (``SETUPS``): pick the app or a passkey, see the recovery
codes once, and say they are saved. Only then is anything stored; every other session of the account ends.

**Signing in:** after the right password there is no session yet, only a started sign-in (``STARTED``) for 5 minutes,
tied to that browser by a cookie. Both live in this process (one API worker, ADR-001): a restart only means starting
again. ``api/auth.py`` starts every session in one place (``_signed_in``), which asks here, so no way in can forget it.

**Guessing.** A code works once, also within its 30 seconds. Five wrong ones end a started sign-in, ten in 15 minutes
make the account's app codes wait, and after 50 in a row they stop until a passkey or a recovery code was used (NIST SP
800-63B-4 §3.2.2 allows 100). After five the learner is told, since whoever got that far knows the password. Recovery
codes have 80 random bits, so guessing them is hopeless; only their number per address is limited, and nobody can lock
the learner out of them.

**The app's secret** must be readable by the server, so it is encrypted to the server's key (``ai/keys.py``), which is
in no backup. When it cannot be opened (a restore without that key), app codes are refused; never let through.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pyrage
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .. import clock, totp
from ..ai import keys
from ..errors import ApiError
from ..models import AuthSession, Passkey, RecoveryCode, SecondStep, SecondStepRemoval, User
from ..security import LoginRateLimiter
from . import account_notices, addresses
from .events import audit
from .operators import needs_second_step

CODES = 10
FEW_CODES = 3  # at this many left, Today suggests a new set
CODE_BYTES = 10  # 80 bits
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford's: no I, L, O or U to misread
SETUP_MINUTES = 30
STARTED_MINUTES = 5
MAX_WRONG = 5  # in one started sign-in
PER_ACCOUNT, WINDOW_SECONDS = 10, 15 * 60
REMOVAL_WAITS = SecondStepRemoval.cancelled_at.is_(None) & SecondStepRemoval.done_at.is_(None)
STOP_AFTER = 50  # wrong app codes in a row
TELL_EVERY = timedelta(hours=24)

WHERE = "Settings › Account & system › Sign-in"


# ---------------------------------------------------------------- recovery codes


def new_codes() -> list[str]:
    out = []
    for _ in range(CODES):
        bits = int.from_bytes(secrets.token_bytes(CODE_BYTES), "big")
        text = "".join(ALPHABET[(bits >> (5 * i)) & 31] for i in range(16))
        out.append("-".join(text[i : i + 4] for i in range(0, 16, 4)))
    return out


def _digest(code: str) -> str:
    """The same code however it was typed: spaces, dashes and small letters do not matter, nor O for 0 or I for 1."""
    plain = re.sub(r"[\s\-–—]", "", code).upper().translate(str.maketrans("OIL", "011"))
    return hashlib.sha256(plain.encode()).hexdigest()


def _store_codes(db: Session, user_id: uuid.UUID, digests: list[str]) -> None:
    db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    db.add_all(RecoveryCode(user_id=user_id, code_sha256=d, created_at=clock.now()) for d in digests)


def codes_left(db: Session, user_id: uuid.UUID) -> int:
    query = select(func.count(RecoveryCode.id)).where(RecoveryCode.user_id == user_id, RecoveryCode.used_at.is_(None))
    return int(db.scalar(query) or 0)


# ---------------------------------------------------------------- the app's secret


def _seal(user_id: uuid.UUID, secret: bytes) -> bytes:
    return pyrage.encrypt(user_id.bytes + secret, [keys._identity().to_public()])


def _open(row: SecondStep) -> bytes | None:
    """The secret, or None when this server's key cannot open it. It names its account, so a row copied to another
    account in the database is no use either."""
    if row.app_secret is None:
        return None
    try:
        raw = pyrage.decrypt(row.app_secret, [keys._identity()])
    except (pyrage.DecryptError, pyrage.IdentityError, ValueError, OSError):
        return None
    return raw[16:] if hmac.compare_digest(raw[:16], row.user_id.bytes) else None


# ---------------------------------------------------------------- what an account has


def find(db: Session, user_id: uuid.UUID, lock: bool = False) -> SecondStep | None:
    """The account's second step as the database has it now. Sessions here do not flush by themselves, and reading
    again would silently undo a change not yet written (a used code!), so it is written first."""
    db.flush()
    query = select(SecondStep).where(SecondStep.user_id == user_id).execution_options(populate_existing=True)
    return db.scalar(query.with_for_update() if lock else query)


def _passkeys(db: Session, user_id: uuid.UUID) -> int:
    return int(db.scalar(select(func.count(Passkey.id)).where(Passkey.user_id == user_id)) or 0)


def ways(db: Session, row: SecondStep, rp_id: str | None) -> dict[str, bool]:
    """What the page offers as the second step: the app, and a passkey of the address it is open at."""
    here = rp_id is not None and db.scalar(
        select(Passkey.id).where(Passkey.user_id == row.user_id, Passkey.rp_id == rp_id).limit(1)
    )
    return {"app": row.app_secret is not None, "passkey": bool(here)}


def view(db: Session, user: User) -> dict[str, Any]:
    """Settings › Sign-in › Two-step sign-in."""
    row = find(db, user.id)
    if row is None:
        return {"on": False, "required": needs_second_step(user)}
    return {
        "on": True,
        "required": needs_second_step(user),
        "turned_on_at": row.turned_on_at.isoformat(),
        "app_added_at": row.app_added_at.isoformat() if row.app_secret is not None and row.app_added_at else None,
        "app_readable": row.app_secret is None or _open(row) is not None,
        "app_stopped": row.app_failures >= STOP_AFTER,
        "codes_left": codes_left(db, user.id),
        "codes_total": CODES,
        "codes_made_at": row.codes_made_at.isoformat(),
        "codes_restored": row.codes_restored,
        "few_codes": codes_left(db, user.id) <= FEW_CODES,
    }


def attention_item(db: Session, user: User) -> dict[str, Any] | None:
    """Today: the operator of a Cloud server has to turn it on, new recovery codes are needed, or the app's codes do
    not work here."""
    row = find(db, user.id)
    if row is None:
        if not needs_second_step(user):
            return None
        title = "Turn on two-step sign-in"
        text = f"The operator of this server needs it: until then Settings › Server and backups stay closed. {WHERE}."
        return {"kind": "account", "id": "second_step", "course_id": None, "title": title, "text": text}
    left = codes_left(db, user.id)
    if row.app_secret is not None and _open(row) is None:
        title = "Your authenticator app does not work here any more"
        text = f"The server was restored without the key its codes need. Set the app up again in {WHERE}."
    elif row.codes_restored:
        title = "Make new recovery codes"
        text = f"RecallSpring was restored from a backup, so codes you used since then would work again. {WHERE}."
    elif left <= FEW_CODES:
        title = "No recovery codes left" if left == 0 else f"{left} recovery code{'' if left == 1 else 's'} left"
        text = f"Make ten new ones in {WHERE} › Two-step sign-in."
    else:
        return None
    return {"kind": "account", "id": "second_step", "course_id": None, "title": title, "text": text}


# ---------------------------------------------------------------- setting it up


@dataclass
class Setup:
    user_id: uuid.UUID
    ends: datetime
    secret: bytes | None = None  # an app being added
    app_step: int | None = None  # set once its first code was right
    digests: list[str] = field(default_factory=list)


class _Kept:
    """Short-lived things in this process. The oldest makes room when there are too many."""

    def __init__(self, limit: int = 1000) -> None:
        self.items: dict[Any, Any] = {}
        self.lock = threading.Lock()
        self.limit = limit

    def put(self, key: Any, value: Any) -> None:
        with self.lock:
            now = clock.now()
            for old in [k for k, v in self.items.items() if v.ends <= now]:
                del self.items[old]
            self.items.pop(key, None)
            if len(self.items) >= self.limit:
                del self.items[next(iter(self.items))]
            self.items[key] = value

    def get(self, key: Any) -> Any | None:
        with self.lock:
            found = self.items.get(key)
        return found if found is not None and found.ends > clock.now() else None

    def drop(self, key: Any) -> None:
        with self.lock:
            self.items.pop(key, None)


SETUPS = _Kept()  # by session


def _setup(user: User, session: AuthSession) -> Setup:
    found = SETUPS.get(session.id)
    if found is None or found.user_id != user.id:
        raise ApiError(409, "second_step_setup_ended", "This took too long or was started elsewhere. Start again.")
    return found


def _new_setup(user: User, session: AuthSession) -> Setup:
    setup = Setup(user.id, clock.now() + timedelta(minutes=SETUP_MINUTES))
    SETUPS.put(session.id, setup)
    return setup


def start_app(user: User, session: AuthSession, label: str) -> dict[str, Any]:
    """A new secret for an authenticator app. Nothing changes until its first code was typed."""
    setup = _new_setup(user, session)
    setup.secret = totp.new_secret()
    link = totp.uri(setup.secret, label)
    return {"key": totp.typed(setup.secret), "link": link, "qr": totp.qr(link)}


def check_app(db: Session, user: User, session: AuthSession, code: str, request_id: str | None) -> list[str] | None:
    """The app's first code. With two-step sign-in off it returns the recovery codes to save next; with it on, the new
    app is in use at once (the one before, if any, stops) and None is returned."""
    setup = _setup(user, session)
    if setup.secret is None:
        raise ApiError(409, "second_step_setup_ended", "Start again with the authenticator app.")
    step = totp.match(setup.secret, "".join(code.split()), clock.now())
    if step is None:
        raise ApiError(
            403,
            "second_step_wrong",
            "That is not the code the app shows now. Check that the phone sets its time automatically.",
        )
    setup.app_step = step
    _lock_user(db, user.id)
    row = find(db, user.id, lock=True)
    if row is None:
        return _give_codes(setup)
    first = row.app_secret is None
    _use_app(row, user.id, setup)
    SETUPS.drop(session.id)
    _changed(db, user, account_notices.STEP_APP, "auth.second_step_app", {"first": first}, request_id)
    return None


def _use_app(row: SecondStep, user_id: uuid.UUID, setup: Setup) -> None:
    assert setup.secret is not None and setup.app_step is not None
    row.app_secret = _seal(user_id, setup.secret)
    row.app_added_at = clock.now()
    row.app_last_step, row.app_failures = setup.app_step, 0


def _give_codes(setup: Setup) -> list[str]:
    codes = new_codes()
    setup.digests = [_digest(c) for c in codes]
    return codes


def start_codes(db: Session, user: User, session: AuthSession, rp_id: str | None) -> list[str]:
    """Ten recovery codes, shown once. With two-step sign-in off this starts turning it on with a passkey; with it on
    they replace the old ones. Either way only after ``saved``."""
    row = find(db, user.id)
    if row is None and not _passkey_at(db, user.id, rp_id):
        raise ApiError(
            409, "no_passkey_here", "Add a passkey at this address first, or use an authenticator app instead."
        )
    return _give_codes(_new_setup(user, session))


def _passkey_at(db: Session, user_id: uuid.UUID, rp_id: str | None) -> bool:
    query = select(Passkey.id).where(Passkey.user_id == user_id, Passkey.rp_id == rp_id).limit(1)
    return rp_id is not None and db.scalar(query) is not None


def saved(db: Session, user: User, session: AuthSession, request_id: str | None) -> int:
    """The learner saved the recovery codes: turn two-step sign-in on, or replace the codes. Returns how many other
    sessions ended."""
    setup = _setup(user, session)
    if not setup.digests:
        raise ApiError(409, "second_step_setup_ended", "Start again.")
    _lock_user(db, user.id)  # a sign-in with only the password either ends here or sees that it is on (_signed_in)
    row, now, ended = find(db, user.id, lock=True), clock.now(), 0
    if row is None:
        if setup.app_step is None and _passkeys(db, user.id) == 0:
            raise ApiError(409, "no_passkey_here", "The passkey was removed meanwhile. Start again.")
        row = SecondStep(user_id=user.id, turned_on_at=now, codes_made_at=now)
        if setup.app_step is not None:
            _use_app(row, user.id, setup)
        db.add(row)
        ended = end_other_sessions(db, user.id, session.id)
        with_ = "app" if setup.app_step is not None else "passkey"
        _changed(
            db, user, account_notices.STEP_ON, "auth.second_step_on", {"with": with_, "signed_out": ended}, request_id
        )
    else:
        row.codes_made_at, row.codes_restored = now, False
        _changed(db, user, account_notices.STEP_CODES, "auth.second_step_codes", None, request_id)
    _store_codes(db, user.id, setup.digests)
    SETUPS.drop(session.id)
    return ended


def _lock_user(db: Session, user_id: uuid.UUID) -> None:
    """The order of locks everywhere: links, the account, its second step."""
    db.scalar(select(User.id).where(User.id == user_id).with_for_update())


def end_other_sessions(db: Session, user_id: uuid.UUID, keep: uuid.UUID | None) -> int:
    query = update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    if keep is not None:
        query = query.where(AuthSession.id != keep)
    return db.execute(query.values(revoked_at=clock.now())).rowcount or 0


def _changed(
    db: Session, user: User, kind: str, action: str, details: dict[str, Any] | None, request_id: str | None
) -> None:
    """History, the notice on Today and in Settings, and the message to the confirmed address."""
    audit(
        db,
        actor_id=user.id,
        action=action,
        target_type="user",
        target_id=user.id,
        details=details,
        request_id=request_id,
    )
    account_notices.replace(db, user.id, kind)
    addresses.tell(db, user, kind)


# ---------------------------------------------------------------- turning it off


def turn_off(db: Session, user: User, request_id: str | None) -> None:
    if needs_second_step(user):
        raise ApiError(
            409,
            "second_step_required",
            "The operator of this server needs two-step sign-in. You can replace the app, the passkeys and the "
            "recovery codes, but not turn it off.",
        )
    _lock_user(db, user.id)
    if find(db, user.id, lock=True) is None:
        return
    _erase(db, user.id)
    _changed(db, user, account_notices.STEP_OFF, "auth.second_step_off", None, request_id)


def remove(db: Session, user: User) -> int:
    """Without the learner's own second step: after the 72 hours, or on the server (second_step_removal.py). Every
    session ends. The caller holds the account's lock, records it and tells the learner."""
    _erase(db, user.id)
    return end_other_sessions(db, user.id, None)


def stop_removal(db: Session, user_id: uuid.UUID, now: datetime) -> None:
    """A removal that waits has nothing left to do."""
    db.execute(
        update(SecondStepRemoval)
        .where(SecondStepRemoval.user_id == user_id, REMOVAL_WAITS)
        .values(cancelled_at=now)
        .execution_options(synchronize_session=False)
    )


def _erase(db: Session, user_id: uuid.UUID) -> None:
    stop_removal(db, user_id, clock.now())
    db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    db.execute(delete(SecondStep).where(SecondStep.user_id == user_id).execution_options(synchronize_session=False))


def remove_app(db: Session, user: User, request_id: str | None) -> None:
    _lock_user(db, user.id)
    row = find(db, user.id, lock=True)
    if row is None or row.app_secret is None:
        return
    if _passkeys(db, user.id) == 0:
        raise _last_way("The app", user)
    row.app_secret, row.app_added_at, row.app_failures = None, None, 0
    _changed(db, user, account_notices.STEP_APP, "auth.second_step_app_removed", None, request_id)


def keep_one_way(db: Session, user: User) -> None:
    """Before a passkey is removed: the last way to take the second step stays while two-step sign-in is on."""
    _lock_user(db, user.id)
    row = find(db, user.id, lock=True)
    if row is not None and row.app_secret is None and _passkeys(db, user.id) <= 1:
        raise _last_way("This passkey", user)


def _last_way(what: str, user: User) -> ApiError:
    first = f"{what} is your only second step. Add another passkey or an authenticator app first"
    return ApiError(
        409, "last_second_step", first + ("." if needs_second_step(user) else ", or turn two-step sign-in off.")
    )


# ---------------------------------------------------------------- a sign-in that waits for the second step


@dataclass
class Started:
    user_id: uuid.UUID
    ends: datetime
    password_hash: str  # a password changed meanwhile ends it
    method: str
    wrong: int = 0


STARTED = _Kept()  # by the browser's cookie, as a hash


def start(user: User, method: str) -> str:
    token = secrets.token_urlsafe(32)
    ends = clock.now() + timedelta(minutes=STARTED_MINUTES)
    STARTED.put(hashlib.sha256(token.encode()).hexdigest(), Started(user.id, ends, user.password_hash, method))
    return token


def _expired() -> ApiError:
    return ApiError(403, "second_step_expired", "This sign-in took too long or was ended. Start again.")


def started(db: Session, token: str | None) -> tuple[str, Started, User]:
    key = hashlib.sha256((token or "").encode()).hexdigest()
    found = STARTED.get(key)
    if found is None:
        raise _expired()
    user = db.get(User, found.user_id, populate_existing=True)
    if user is None or user.deleted_at is not None or user.password_hash != found.password_hash:
        STARTED.drop(key)
        raise _expired()
    return key, found, user


def finish(key: str) -> None:
    STARTED.drop(key)


def wrong_again(db: Session, key: str, found: Started) -> None:
    """One more wrong answer; the fifth ends the started sign-in, and the learner hears that someone has their
    password."""
    found.wrong += 1
    if found.wrong >= MAX_WRONG:
        STARTED.drop(key)
        _tell_guessing(db, found.user_id)
        db.commit()


# ---------------------------------------------------------------- checking a code


def needed() -> ApiError:
    return ApiError(403, "second_step_needed", "This account uses two-step sign-in. Add a code or use a passkey.")


def check(db: Session, user: User, code: str, limiter: LoginRateLimiter, client: str) -> str:
    """Accept an app code or a recovery code, once; returns which it was. The caller commits. A wrong one is counted and
    committed here, after everything else of the request was rolled back."""
    given = "".join(code.split())
    _lock_user(db, user.id)
    row = find(db, user.id, lock=True)
    if row is None:  # turned off this moment
        raise _expired()
    if re.fullmatch(r"\d{6}", given):
        _check_app(db, user, row, given, limiter)
        return "app"
    key = f"recovery|{user.id}|{client}"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many wrong recovery codes. Try again in 15 minutes.")
    used = db.scalar(
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user.id, RecoveryCode.code_sha256 == _digest(given), RecoveryCode.used_at.is_(None)
        )
        .values(used_at=clock.now())
        .returning(RecoveryCode.id)
    )
    if used is None:
        _wrong(db, user.id, "recovery_code", limiter, key)
        raise ApiError(403, "second_step_wrong", "That recovery code does not work: it is wrong or was already used.")
    row.app_failures = 0
    left = codes_left(db, user.id)
    _changed(db, user, account_notices.STEP_USED, "auth.recovery_code_used", {"left": left}, None)
    return "recovery_code"


def _check_app(db: Session, user: User, row: SecondStep, given: str, limiter: LoginRateLimiter) -> None:
    if row.app_secret is None:
        raise ApiError(
            403, "second_step_wrong", "This account has no authenticator app. Use a passkey or a recovery code."
        )
    if row.app_failures >= STOP_AFTER:
        raise ApiError(
            403,
            "second_step_stopped",
            "App codes are stopped after too many wrong ones. Use a passkey or a recovery code; they then work again.",
        )
    key = f"app|{user.id}"
    if limiter.blocked(key):
        raise ApiError(
            429, "too_many_attempts", "Too many wrong codes. Wait 15 minutes, or use a passkey or a recovery code."
        )
    secret = _open(row)
    if secret is None:
        raise ApiError(
            409,
            "app_codes_unreadable",
            "This server cannot check app codes after a restore. Use a recovery code, then set the app up again.",
        )
    step = totp.match(secret, given, clock.now())
    if step is None or step <= row.app_last_step:
        _wrong(db, user.id, "app", limiter, key)
        raise ApiError(
            403,
            "second_step_wrong",
            "That code does not work. Use the one the app shows now."
            if step is None
            else "That code was already used. Wait for the next one.",
        )
    row.app_last_step, row.app_failures = step, 0


def _wrong(db: Session, user_id: uuid.UUID, method: str, limiter: LoginRateLimiter, key: str) -> None:
    db.rollback()
    limiter.record_failure(key)
    _lock_user(db, user_id)
    row = find(db, user_id, lock=True)
    if row is None:  # turned off this moment
        return
    if method == "app":
        row.app_failures = min(row.app_failures + 1, 32_000)
        if row.app_failures % MAX_WRONG == 0:  # also spread over several sign-ins, or with a link
            _tell_guessing(db, user_id)
    audit(db, actor_id=user_id, action="auth.second_step_failed", details={"method": method})
    db.commit()


def _tell_guessing(db: Session, user_id: uuid.UUID) -> None:
    """Whoever types wrong codes got the password right before. Told once a day, so a guesser cannot flood a mailbox."""
    user = db.get(User, user_id)
    if user is None or account_notices.recently(db, user_id, account_notices.STEP_GUESS, TELL_EVERY):
        return
    account_notices.replace(db, user_id, account_notices.STEP_GUESS)
    addresses.tell(db, user, account_notices.STEP_GUESS)


def passkey_used(db: Session, user_id: uuid.UUID) -> None:
    """A passkey proves it is the learner: stopped app codes work again."""
    db.execute(
        update(SecondStep).where(SecondStep.user_id == user_id, SecondStep.app_failures > 0).values(app_failures=0)
    )
