"""The browser check before a public form sends a message (2026-12-21).

Four forms anybody can send without an account make RecallSpring write to somebody: a code for a new account, a code
for an invitation, a link for a forgotten password and a request for an invitation. Limits per network address stop
one computer, not many. So before such a form is sent, the browser solves a task this server has just signed (proof
of work, the ALTCHA v2 format: PBKDF2/SHA-256 over a nonce and a counter). It takes about a second on a phone, it costs
the server one HMAC to check, and each task works once. Nobody solves a puzzle: the page only says that it checks.

On by default where one server holds many learners (RS_DEPLOYMENT=cloud); RS_PUBLIC_CHECK turns it on or off.
The secret that signs the tasks is in ``secrets_dir/browser-check.key`` (owner only), never in the database or a
backup. A used task is kept as a SHA-256 of its signature for an hour, with nothing about who sent it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

import altcha
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import UsedCheck

ALGORITHM = "PBKDF2/SHA-256"
LIFETIME = timedelta(minutes=5)  # a task not sent by then is refused; the page takes a new one by itself
KEPT = timedelta(hours=1)  # used tasks count towards the load, then go
BUSY = 30  # used tasks in an hour above which the tasks get bigger
FORMS = ("sign_up", "join", "forgot_password", "invitation_request")
MAX_PAYLOAD = 4096


def on() -> bool:
    s = get_settings()
    return s.public_check if s.public_check is not None else s.deployment == "cloud"


def _path() -> Path:
    return Path(get_settings().secrets_dir) / "browser-check.key"


def _key() -> bytes:
    """The signing secret, made on first use. Two processes starting together both end up with the first one."""
    path = _path()
    try:
        return bytes.fromhex(path.read_text().strip())
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return bytes.fromhex(path.read_text().strip())
    with os.fdopen(fd, "w") as f:
        f.write(secrets.token_hex(32))
    return bytes.fromhex(path.read_text().strip())


def _keys() -> tuple[bytes, bytes]:
    """One secret for the task, another for its answer, both from the file."""
    key = _key()
    return (
        hmac.new(key, b"challenge", hashlib.sha256).digest(),
        hmac.new(key, b"derived-key", hashlib.sha256).digest(),
    )


def load(db: Session) -> int:
    since = clock.now() - KEPT
    return db.scalar(select(func.count()).select_from(UsedCheck).where(UsedCheck.used_at > since)) or 0


def factor(used: int) -> int:
    """1 normally, 2 above BUSY used tasks in an hour, 4 above twice that: never more."""
    return 1 if used < BUSY else 2 if used < 2 * BUSY else 4


def issue(db: Session) -> dict[str, Any]:
    """A fresh task. The counter that solves it is chosen at random below the limit, so a browser tries half of it
    on average; the server finds the answer with one derivation and signs it, so checking needs no derivation."""
    s = get_settings()
    size = s.check_counter * factor(load(db))
    task_key, answer_key = _keys()
    until = int((clock.now() + LIFETIME).timestamp())
    challenge = altcha.create_challenge(
        ALGORITHM,
        s.check_cost,
        counter=secrets.randbelow(size),
        data={"until": until},  # signed; checked against this server's clock, not the library's
        hmac_secret=task_key,
        hmac_key_secret=answer_key,
    )
    return {"challenge": challenge.to_dict(), "until": until}


def require(db: Session, payload: str | None, form: str) -> None:
    """Refuse the form unless ``payload`` solves a task of this server that is still valid and was never used.
    Nothing is written when it fails."""
    if not on():
        return
    assert form in FORMS
    if not payload or len(payload) > MAX_PAYLOAD:
        raise ApiError(422, "check_failed", "The browser check did not pass. Try again.")
    task_key, answer_key = _keys()
    try:
        parsed = altcha.Payload.from_base64(payload)
        until = (parsed.challenge.parameters.data or {}).get("until")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ApiError(422, "check_failed", "The browser check did not pass. Try again.") from None
    result = altcha.verify_solution(parsed, task_key, hmac_key_secret=answer_key)
    if not result.verified or not isinstance(until, int):
        raise ApiError(422, "check_failed", "The browser check did not pass. Try again.")
    if until < clock.now().timestamp():
        raise ApiError(422, "check_expired", "The browser check took too long. Try again.")
    seen = hashlib.sha256(str(parsed.challenge.signature).encode()).hexdigest()
    try:
        with db.begin_nested():
            db.add(UsedCheck(id=seen, form=form, used_at=clock.now()))
    except IntegrityError:
        raise ApiError(422, "check_failed", "The browser check did not pass. Try again.") from None


def run_due() -> int:
    """Housekeeping: forget used tasks after an hour."""
    with new_session() as db:
        gone = db.execute(delete(UsedCheck).where(UsedCheck.used_at <= clock.now() - KEPT)).rowcount or 0
        db.commit()
    return gone


def payload_for_test(task: dict[str, Any]) -> str:
    """Solve a task as a browser would (tests and the command line only)."""
    challenge = altcha.Challenge.from_dict(task["challenge"])
    solution = altcha.solve_challenge(challenge, timeout=30)
    assert solution is not None
    body = {"challenge": challenge.to_dict(), "solution": solution.to_dict()}
    return base64.b64encode(json.dumps(body).encode()).decode()
