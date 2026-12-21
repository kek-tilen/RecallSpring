from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import exists, select, text, update
from sqlalchemy.orm import Session

from .. import clock, setup_link
from ..config import get_settings
from ..db import get_db
from ..deps import Ctx, csrf_ctx, leaving_csrf_ctx, leaving_ctx
from ..errors import ApiError
from ..models import AuthSession, SecondStep, User
from ..schemas import FirstRunIn, LoginIn, SessionOut, UserOut
from ..security import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    LoginRateLimiter,
    create_session,
    fold_username,
    hash_password,
    verify_password,
)
from ..services import (
    account_notices,
    accounts,
    addresses,
    alerts,
    browser_check,
    invitation_requests,
    mail,
    new_password,
    oauth,
    passkeys,
    second_step,
    sign_up,
    suspension,
    terms,
    timezones,
)
from ..services.events import audit

router = APIRouter(prefix="/auth", tags=["auth"])

SECOND_COOKIE = "rs_second"  # this browser gave the right password and still owes the second step (second_step.py)
SECOND_PATH = "/api/v1/auth/second-step"


@router.post("/login", response_model=SessionOut, responses={202: {"description": "The second step comes next."}})
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Sign in with the password. With two-step sign-in on, the answer is 202 without a session: it says what the
    second step can be, and ``/auth/second-step`` takes it from the same browser within 5 minutes."""
    limiter: LoginRateLimiter = request.app.state.login_limiter
    per_account: LoginRateLimiter = request.app.state.account_limiter
    client = request.client.host if request.client else "unknown"
    name = fold_username(payload.username)
    limit_key = f"{client}|{name}"
    if limiter.blocked(limit_key):
        raise ApiError(429, "too_many_attempts", "Too many failed sign-in attempts. Try again later.")
    # Also per account from any address (ADR-016 §10): only password sign-in waits; a passkey and a sign-in link
    # still work, so someone guessing cannot lock the learner out. Counted for any name, so it reveals no account.
    if per_account.blocked(name):
        raise ApiError(
            429,
            "too_many_attempts_account",
            f"Too many failed sign-ins for this account. Try again in {per_account.window // 60} minutes, or sign in "
            "with a passkey or a sign-in link from the operator.",
        )

    user = db.scalar(select(User).where(User.username == name, User.deleted_at.is_(None)))
    if not verify_password(user.password_hash if user else None, payload.password):
        limiter.record_failure(limit_key)
        per_account.record_failure(name)
        audit(db, actor_id=user.id if user else None, action="auth.login_failed")
        db.commit()
        raise ApiError(401, "invalid_credentials", "Username or password is incorrect.")
    assert user is not None

    limiter.reset(limit_key)
    per_account.reset(name)  # the learner's own password: the guesses before it no longer count
    return _signed_in(db, user, request)


def _signed_in(
    db: Session,
    user: User,
    request: Request,
    status_code: int = 200,
    method: str = "password",
    confirmed: bool = False,
    second: str | None = None,
) -> JSONResponse:
    """Start a session for ``user`` (audited) and set its cookies. Over HTTPS (also behind a trusted proxy that says
    so) the cookies are always Secure, even where RS_COOKIE_SECURE is off for http://127.0.0.1 (Docker).
    ``confirmed``: they chose the password just now, so it is them for the usual 5 minutes.

    Every way of signing in ends here (password, passkey, links, first run), so this is also where two-step sign-in is
    asked for: ``second`` is what was given (``app``, ``recovery_code``, ``passkey``). Without it the browser gets no
    session, only a started sign-in. With it, it is them for the usual 5 minutes."""
    suspension.refuse_closed(db, user)
    settings = get_settings()
    secure = settings.cookie_secure or request.url.scheme == "https"
    # Waits for someone turning two-step sign-in on this moment, who then ends this session or is seen here.
    db.scalar(select(User.id).where(User.id == user.id).with_for_update(read=True))
    step = second_step.find(db, user.id)
    if step is not None and second is None:
        return _second_step_next(db, user, request, method, step, secure)
    token, csrf, session = create_session(db, user, settings.session_ttl_hours)
    if confirmed or step is not None:
        session.confirmed_at = clock.now()
    if second == "passkey":
        second_step.passkey_used(db, user.id)
    details = {"method": method} if method != "password" else {}
    if step is not None and method != "passkey":
        details["second"] = str(second)
    audit(db, actor_id=user.id, action="auth.login", details=details or None)
    db.commit()

    body = SessionOut(user=UserOut.model_validate(user), expires_at=session.expires_at).model_dump(mode="json")
    response = JSONResponse(body, status_code=status_code)
    max_age = settings.session_ttl_hours * 3600
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    response.set_cookie(CSRF_COOKIE, csrf, max_age=max_age, httponly=False, secure=secure, samesite="strict", path="/")
    response.delete_cookie(SECOND_COOKIE, path=SECOND_PATH)
    return response


# ---------------------------------------------------------------- the second step (services/second_step.py)


class PasskeyFinishIn(BaseModel):
    challenge_id: str = Field(min_length=8, max_length=64)
    credential: dict[str, Any]


class SecondCodeIn(BaseModel):
    """Six digits from the authenticator app, or a recovery code."""

    code: str = Field(min_length=6, max_length=40)


def _rp(request: Request) -> str | None:
    """The address passkeys belong to where this page is open."""
    where = passkeys.party(request.headers.get("origin"))
    return where.rp_id if where else None


def _second_step_next(
    db: Session, user: User, request: Request, method: str, step: SecondStep, secure: bool
) -> JSONResponse:
    ways = second_step.ways(db, step, _rp(request))
    db.commit()
    body = {"second_step": ways, "minutes": second_step.STARTED_MINUTES}
    response = JSONResponse(body, status_code=202, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        SECOND_COOKIE,
        second_step.start(user, method),
        max_age=second_step.STARTED_MINUTES * 60,
        httponly=True,
        secure=secure,
        samesite="strict",
        path=SECOND_PATH,
    )
    return response


def _second_limiter(request: Request) -> LoginRateLimiter:
    return request.app.state.second_step_limiter


def _same_site(request: Request) -> None:
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-in page in RecallSpring itself.")


@router.post("/second-step", response_model=SessionOut)
def second_step_code(
    payload: SecondCodeIn,
    request: Request,
    background: BackgroundTasks,
    rs_second: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Finish a sign-in that started in this browser, with an app code or a recovery code."""
    _same_site(request)
    key, found, user = second_step.started(db, rs_second)
    background.add_task(mail.deliver)
    try:
        used = second_step.check(db, user, payload.code, _second_limiter(request), _client(request))
    except ApiError as exc:
        if exc.code == "second_step_wrong":
            second_step.wrong_again(db, key, found)
        raise
    second_step.finish(key)
    return _signed_in(db, user, request, method=found.method, second=used)


@router.post("/second-step/passkey/options")
def second_step_passkey_options(
    request: Request,
    rs_second: str | None = Cookie(default=None),
    origin: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    _same_site(request)
    _, _, user = second_step.started(db, rs_second)
    body = passkeys.authentication_options(origin, "second", db, user, client=_client(request))
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/second-step/passkey", response_model=SessionOut)
def second_step_passkey(
    payload: PasskeyFinishIn,
    request: Request,
    rs_second: str | None = Cookie(default=None),
    origin: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    _same_site(request)
    key, found, user = second_step.started(db, rs_second)
    try:
        _passkey_of(db, user, origin, "second", payload)
    except ApiError as exc:
        if exc.status == 401:
            second_step.wrong_again(db, key, found)
        raise
    second_step.finish(key)
    return _signed_in(db, user, request, method=found.method, second="passkey")


def _passkey_of(db: Session, user: User, origin: str | None, purpose: str, given: PasskeyFinishIn) -> None:
    row = passkeys.authenticate(db, origin, purpose, given.challenge_id, given.credential)
    if row.user_id != user.id:  # a prompt for another account
        raise ApiError(401, "passkey_failed", "That passkey did not work here. Try again or use a code.")


@router.post("/logout", status_code=204)
def logout(ctx: Ctx = Depends(leaving_csrf_ctx), db: Session = Depends(get_db)) -> Response:
    session = db.merge(ctx.session)
    session.revoked_at = clock.now()
    audit(db, actor_id=ctx.user.id, action="auth.logout", request_id=ctx.request_id)
    db.commit()
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return response


@router.get("/session", response_model=SessionOut)
def session_info(ctx: Ctx = Depends(leaving_ctx)) -> SessionOut:
    return SessionOut(user=UserOut.model_validate(ctx.user), expires_at=ctx.session.expires_at)


@router.get("/suspension")
def suspension_info(ctx: Ctx = Depends(leaving_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Why the account is suspended and, when that is planned, when it will be deleted; null while it is not."""
    return {"suspension": suspension.view(db, ctx.user)}


# ---------------------------------------------------------------- passkeys and password (docs/08 -> Passkeys)


class ConfirmIn(BaseModel):
    """``code``: an app or recovery code, needed with two-step sign-in on."""

    password: str = Field(min_length=1, max_length=1024)
    code: str | None = Field(default=None, min_length=6, max_length=40)


class PasswordIn(BaseModel):
    """The current password, or a passkey used for exactly this (``/auth/confirm/passkey/options``) by a learner who
    forgot it."""

    current_password: str | None = Field(default=None, min_length=1, max_length=1024)
    passkey: PasskeyFinishIn | None = None
    code: str | None = Field(default=None, min_length=6, max_length=40)  # with the password, as in ConfirmIn
    new_password: str = Field(min_length=12, max_length=256)

    @model_validator(mode="after")
    def one_proof(self) -> PasswordIn:
        if (self.current_password is None) == (self.passkey is None):
            raise ValueError("Send the current password or a passkey.")
        return self


class PasskeyRenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _limiter(request: Request) -> LoginRateLimiter:
    return request.app.state.login_limiter


def _session(db: Session, ctx: Ctx) -> AuthSession:
    assert ctx.session is not None
    return db.merge(ctx.session)


def _sign_in_view(db: Session, ctx: Ctx) -> dict[str, Any]:
    return {
        **passkeys.view(db, ctx.user, ctx.session),
        "notices": account_notices.open_notices(db, ctx.user),
        "email": addresses.view(db, ctx.user),
        "second_step": second_step.view(db, ctx.user),
    }


def _second_too(db: Session, user: User, code: str | None, request: Request) -> None:
    """After the right password, for someone who is signed in: the second step as well, when it is on."""
    if second_step.find(db, user.id) is None:
        return
    if code is None:
        raise second_step.needed()
    second_step.check(db, user, code, _second_limiter(request), _client(request))


# ---------------------------------------------------------------- the e-mail address (services/addresses.py)


class EmailIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class PublicFormIn(BaseModel):
    """A form anybody can send that makes RecallSpring write to somebody (services/browser_check.py). ``check``: the
    solved task. ``website``: a field people never see; whatever fills it is answered as usual and nothing is sent."""

    email: str = Field(min_length=3, max_length=254)
    check: str | None = Field(default=None, max_length=browser_check.MAX_PAYLOAD)
    website: str | None = Field(default=None, max_length=200)

    def program(self) -> bool:
        return bool(self.website)


@router.get("/check")
def browser_check_task(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """A fresh task for the browser check, before a public form is sent. Cheap for the server, about a second for a
    phone; each works once, for five minutes."""
    if not browser_check.on():
        raise ApiError(404, "check_off", "This server does not ask for a browser check.")
    limiter: LoginRateLimiter = request.app.state.check_limiter
    client = _client(request)
    limiter.sweep()
    if limiter.blocked(client):
        raise ApiError(429, "too_many_attempts", "Too many checks were asked for from here. Try again in an hour.")
    limiter.record_failure(client)
    return JSONResponse(browser_check.issue(db), headers={"Cache-Control": "no-store"})


class MailCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=12)


def _fresh_view(db: Session, ctx: Ctx) -> dict[str, Any]:
    user = db.get(User, ctx.user.id, populate_existing=True)
    return _sign_in_view(db, Ctx(user=user or ctx.user, session=ctx.session, request_id=ctx.request_id))


@router.post("/email")
def send_email_code(
    payload: EmailIn, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Send a code to an address. It counts once the code was typed; until then the earlier address stays."""
    passkeys.require_confirmed(ctx.session)
    addresses.start_change(db, ctx.user, payload.email)
    db.commit()
    background.add_task(mail.deliver)
    return _sign_in_view(db, ctx)


@router.post("/email/confirm")
def confirm_email(
    payload: MailCodeIn, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    addresses.confirm_change(db, ctx.user, payload.code, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _fresh_view(db, ctx)


@router.post("/email/keep")
def keep_email(ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The address put back from a message is the learner's own: a forgotten password works by e-mail again."""
    passkeys.require_confirmed(ctx.session)
    addresses.keep(db, ctx.user, ctx.request_id)
    db.commit()
    return _fresh_view(db, ctx)


@router.delete("/email")
def remove_email(
    background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    passkeys.require_confirmed(ctx.session)
    addresses.remove(db, ctx.user, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _fresh_view(db, ctx)


@router.post("/notices/{notice_id}/close")
def close_notice(notice_id: uuid.UUID, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The learner knows about it: hidden on Today and in Settings, kept in History."""
    account_notices.close(db, ctx.user, notice_id)
    db.commit()
    return _sign_in_view(db, ctx)


@router.post("/notices/{notice_id}/cancel-link")
def cancel_sign_in_link(
    notice_id: uuid.UUID, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The learner did not ask for the operator's sign-in link: it stops working at once."""
    cancelled = account_notices.cancel_link(db, ctx.user, notice_id, ctx.request_id)
    db.commit()
    if cancelled:
        background.add_task(alerts.send, "sign_in_link_cancelled")
    return _sign_in_view(db, ctx)


@router.post("/notices/{notice_id}/stop-removal")
def stop_second_step_removal(
    notice_id: uuid.UUID, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The learner keeps two-step sign-in: the operator's removal stops. Any signed-in browser may do it."""
    stopped = account_notices.stop_removal_here(db, ctx.user, notice_id, ctx.request_id)
    db.commit()
    if stopped:
        background.add_task(alerts.send, "second_step_removal_stopped")
    return _sign_in_view(db, ctx)


@router.post("/passkey/login/options")
def passkey_login_options(request: Request, origin: str | None = Header(default=None)) -> JSONResponse:
    if _limiter(request).blocked(f"{_client(request)}|passkey"):
        raise ApiError(429, "too_many_attempts", "Too many failed sign-in attempts. Try again later.")
    options = passkeys.authentication_options(origin, "login", client=_client(request))
    return JSONResponse(options, headers={"Cache-Control": "no-store"})


@router.post("/passkey/login", response_model=SessionOut)
def passkey_login(
    payload: PasskeyFinishIn, request: Request, origin: str | None = Header(default=None), db: Session = Depends(get_db)
) -> JSONResponse:
    limiter, key = _limiter(request), f"{_client(request)}|passkey"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many failed sign-in attempts. Try again later.")
    try:
        row = passkeys.authenticate(db, origin, "login", payload.challenge_id, payload.credential)
    except ApiError as exc:
        if exc.status == 401:
            limiter.record_failure(key)
            audit(db, actor_id=None, action="auth.login_failed", details={"method": "passkey"})
            db.commit()
        raise
    user = db.get(User, row.user_id)
    assert user is not None
    limiter.reset(key)
    return _signed_in(db, user, request, method="passkey", second="passkey")


@router.post("/confirm")
def confirm_password(
    payload: ConfirmIn,
    request: Request,
    background: BackgroundTasks,
    ctx: Ctx = Depends(leaving_csrf_ctx),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """ "Confirm it is you" with the password (and a code, with two-step sign-in on): changes to how the account is
    signed in to are allowed for 5 minutes."""
    limiter, key = _limiter(request), f"{_client(request)}|{ctx.user.username}"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many failed attempts. Try again later.")
    if not verify_password(ctx.user.password_hash, payload.password):
        limiter.record_failure(key)
        raise ApiError(401, "invalid_credentials", "That password is not right.")
    limiter.reset(key)
    background.add_task(mail.deliver)
    _second_too(db, ctx.user, payload.code, request)
    session = _session(db, ctx)
    session.confirmed_at = clock.now()
    db.commit()
    return _sign_in_view(db, Ctx(user=ctx.user, session=session, request_id=ctx.request_id))


@router.post("/confirm/passkey/options")
def confirm_passkey_options(
    ctx: Ctx = Depends(leaving_csrf_ctx), origin: str | None = Header(default=None), db: Session = Depends(get_db)
) -> JSONResponse:
    body = passkeys.authentication_options(origin, "confirm", db, ctx.user, ctx.session)
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/confirm/passkey")
def confirm_passkey(
    payload: PasskeyFinishIn,
    request: Request,
    ctx: Ctx = Depends(leaving_csrf_ctx),
    origin: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    limiter, key = _limiter(request), f"{_client(request)}|{ctx.user.username}"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many failed attempts. Try again later.")
    try:
        passkeys.authenticate(db, origin, "confirm", payload.challenge_id, payload.credential, ctx.session)
    except ApiError as exc:
        if exc.status == 401:
            limiter.record_failure(key)
        raise
    limiter.reset(key)
    second_step.passkey_used(db, ctx.user.id)
    session = _session(db, ctx)
    session.confirmed_at = clock.now()
    db.commit()
    return _sign_in_view(db, Ctx(user=ctx.user, session=session, request_id=ctx.request_id))


@router.get("/passkeys")
def list_passkeys(ctx: Ctx = Depends(leaving_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _sign_in_view(db, ctx)


@router.post("/passkeys/options")
def add_passkey_options(
    ctx: Ctx = Depends(csrf_ctx), origin: str | None = Header(default=None), db: Session = Depends(get_db)
) -> JSONResponse:
    passkeys.require_confirmed(ctx.session)
    assert ctx.session is not None
    body = passkeys.registration_options(db, ctx.user, ctx.session, origin)
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/passkeys", status_code=201)
def add_passkey(
    payload: PasskeyFinishIn,
    background: BackgroundTasks,
    ctx: Ctx = Depends(csrf_ctx),
    origin: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    passkeys.require_confirmed(ctx.session)
    assert ctx.session is not None
    row = passkeys.register(db, ctx.user, ctx.session, origin, payload.challenge_id, payload.credential)
    audit(
        db,
        actor_id=ctx.user.id,
        action="auth.passkey_added",
        target_type="passkey",
        target_id=row.id,
        details={"name": row.name, "address": row.rp_id, "synced": row.backed_up},
        request_id=ctx.request_id,
    )
    addresses.tell(db, ctx.user, "passkey_added")
    db.commit()
    background.add_task(mail.deliver)
    return {"passkey": passkeys.item(row), "sign_in": _sign_in_view(db, ctx)}


@router.patch("/passkeys/{passkey_id}")
def rename_passkey(
    passkey_id: uuid.UUID, payload: PasskeyRenameIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    row = passkeys.find(db, ctx.user, passkey_id)
    name = " ".join(payload.name.split())
    if not name:
        raise ApiError(422, "validation_error", "Give the passkey a name.")
    if name != row.name:
        audit(
            db,
            actor_id=ctx.user.id,
            action="auth.passkey_renamed",
            target_type="passkey",
            target_id=row.id,
            details={"from": row.name, "to": name},
            request_id=ctx.request_id,
        )
        row.name = name
        db.commit()
    return _sign_in_view(db, ctx)


@router.delete("/passkeys/{passkey_id}")
def remove_passkey(
    passkey_id: uuid.UUID, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Removed for good (a removed passkey must stop working at once); recorded in History."""
    passkeys.require_confirmed(ctx.session)
    second_step.keep_one_way(db, ctx.user)
    row = passkeys.find(db, ctx.user, passkey_id)
    audit(
        db,
        actor_id=ctx.user.id,
        action="auth.passkey_removed",
        target_type="passkey",
        target_id=row.id,
        details={"name": row.name, "address": row.rp_id},
        request_id=ctx.request_id,
    )
    db.delete(row)
    addresses.tell(db, ctx.user, "passkey_removed")
    db.commit()
    background.add_task(mail.deliver)
    return _sign_in_view(db, ctx)


def set_password(db: Session, user: User, new_password: str, keep_session: uuid.UUID | None) -> int:
    """New password; every other session is signed out (all of them when ``keep_session`` is None), and links that could
    set another one stop working."""
    now = clock.now()
    accounts.withdraw_sign_in_links(db, user.id, now)
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())  # the order a link uses: no deadlock
    addresses.end_password_links(db, user.id, now)
    user.password_hash = hash_password(new_password)
    user.password_changed_at = now
    query = update(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
    if keep_session is not None:
        query = query.where(AuthSession.id != keep_session)
    return db.execute(query.values(revoked_at=now)).rowcount or 0


@router.post("/password")
def change_password(
    payload: PasswordIn,
    request: Request,
    background: BackgroundTasks,
    ctx: Ctx = Depends(csrf_ctx),
    origin: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    limiter, key = _limiter(request), f"{_client(request)}|{ctx.user.username}"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many failed attempts. Try again later.")
    user = db.merge(ctx.user)
    if payload.passkey is not None:
        try:
            used = payload.passkey
            passkeys.authenticate(db, origin, "confirm", used.challenge_id, used.credential, ctx.session)
        except ApiError as exc:
            if exc.status == 401:
                limiter.record_failure(key)
            raise
    elif not verify_password(user.password_hash, payload.current_password or ""):
        limiter.record_failure(key)
        raise ApiError(401, "invalid_credentials", "The current password is not right.")
    elif not passkeys.confirmed(ctx.session):
        background.add_task(mail.deliver)
        _second_too(db, user, payload.code, request)
    limiter.reset(key)
    assert ctx.session is not None
    signed_out = set_password(db, user, payload.new_password, ctx.session.id)
    oauth.end_grants(db, user.id, "password_changed", ctx.request_id)  # assistants that signed in sign in again
    audit(
        db,
        actor_id=user.id,
        action="auth.password_changed",
        target_type="user",
        target_id=user.id,
        details={"signed_out": signed_out},
        request_id=ctx.request_id,
    )
    addresses.tell(db, user, "password_changed")
    db.commit()
    background.add_task(mail.deliver)
    return _sign_in_view(db, Ctx(user=user, session=ctx.session, request_id=ctx.request_id))


# ---------------------------------------------------------------- two-step sign-in in Settings › Sign-in


def _own_session(ctx: Ctx) -> AuthSession:
    passkeys.require_confirmed(ctx.session)
    assert ctx.session is not None
    return ctx.session


def _once(body: dict[str, Any]) -> JSONResponse:
    """Secrets shown once: no cache keeps them."""
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/second-step/app")
def second_step_app(ctx: Ctx = Depends(csrf_ctx)) -> JSONResponse:
    """A new secret for an authenticator app, as a QR code and to type. Nothing changes before its first code."""
    remote = urlsplit(get_settings().remote_url or "").hostname
    label = f"{ctx.user.username}@{remote}" if remote else ctx.user.username
    return _once(second_step.start_app(ctx.user, _own_session(ctx), label))


@router.post("/second-step/app/check")
def second_step_app_check(
    payload: SecondCodeIn, background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """The first code of the new app. ``recovery_codes`` come when two-step sign-in is being turned on; otherwise the
    new app is in use now."""
    assert ctx.session is not None  # it was confirmed when this started; the setup belongs to this session
    codes = second_step.check_app(db, ctx.user, ctx.session, payload.code, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _once({"recovery_codes": codes, "sign_in": _sign_in_view(db, ctx)})


@router.delete("/second-step/app")
def second_step_app_remove(
    background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _own_session(ctx)
    second_step.remove_app(db, ctx.user, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _sign_in_view(db, ctx)


@router.post("/second-step/codes")
def second_step_codes(request: Request, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    """Ten recovery codes: to turn two-step sign-in on with a passkey, or to replace the ones before."""
    return _once({"recovery_codes": second_step.start_codes(db, ctx.user, _own_session(ctx), _rp(request))})


@router.post("/second-step/saved")
def second_step_saved(
    background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The learner saved the codes: now it is on (or the new codes replace the old ones)."""
    assert ctx.session is not None
    ended = second_step.saved(db, ctx.user, ctx.session, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return {"signed_out": ended, "sign_in": _sign_in_view(db, ctx)}


@router.delete("/second-step")
def second_step_off(
    background: BackgroundTasks, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    _own_session(ctx)
    second_step.turn_off(db, ctx.user, ctx.request_id)
    db.commit()
    background.add_task(mail.deliver)
    return _sign_in_view(db, ctx)


# ---------------------------------------------------------------- first run (plan-without-claude.md, Phase 3)

LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
_FIRST_RUN_LOCK = 4318_0001  # pg advisory lock: two first-run requests at once make only one account


def _first_run_refusal(request: Request, with_code: bool = False) -> str | None:
    """None when this browser may create the first account. A valid setup link (setup_link.py) stands in for "this
    computer" (in Docker every browser seems to come from Docker's network) and is the only way in production."""
    settings = get_settings()
    if not settings.first_run_enabled:
        return "disabled"
    if with_code:
        return None
    if settings.environment == "production":
        return "needs_code" if setup_link.pending() else "disabled"
    if (request.client.host if request.client else "") not in LOOPBACK:
        return "needs_code" if setup_link.pending() else "not_local"
    return None


def _cross_site(request: Request, same_origin_ok: bool = False) -> bool:
    """A page on another site must never create the account (no session or CSRF cookie exists yet). With a setup
    link the page may be served at another address (a home server), but it must be RecallSpring's own."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    if not origin:
        return False
    parts = urlsplit(origin)
    if (parts.hostname or "") in LOOPBACK:
        return False
    return not (same_origin_ok and parts.netloc.lower() == (request.headers.get("host") or "").lower())


def _has_users(db: Session) -> bool:
    return bool(db.scalar(select(exists().where(User.id.isnot(None)))))


PRIVACY_URL = "https://recallspring.org/privacy/"
RETENTION_URL = "https://recallspring.org/retention/"


@router.get("/operator")
def operator_info() -> dict[str, Any]:
    """Who runs this server (the controller under the GDPR), from RS_OPERATOR_NAME and RS_OPERATOR_CONTACT, with the
    Privacy Notice and the Data Retention & Deletion Policy. Public: the join and sign-in pages show it."""
    s = get_settings()
    contact = s.operator_contact
    kind = None if contact is None else ("web" if contact.startswith("https://") else "email")
    return {
        "name": s.operator_name,
        "contact": contact,
        "contact_kind": kind,
        "named": s.operator_name is not None and contact is not None,
        "privacy_url": PRIVACY_URL,
        "retention_url": RETENTION_URL,
        "terms": terms.current(),
    }


@router.get("/setup")
def setup_status(request: Request, db: Session = Depends(get_db)) -> dict[str, object]:
    """Whether this install still needs its first account, whether this browser may create it, and whether a
    visitor without an account may ask for an invitation (Cloud only, 2026-12-17). ``password_by_email``: whether
    this server can send a link to someone who forgot their password. ``sign_up``: whether anybody can make an
    account right now (services/sign_up.py); the page then offers that instead of an invitation."""
    needs = not _has_users(db)
    return {
        "needs_setup": needs,
        "refusal": _first_run_refusal(request) if needs else None,
        "invitation_requests": get_settings().deployment == "cloud",
        "password_by_email": not needs and mail.ready(),
        "sign_up": not needs and sign_up.open_now(db),
        "check": browser_check.on(),  # the public forms solve a task first (services/browser_check.py)
    }


@router.post("/setup", status_code=201, response_model=SessionOut)
def first_run(payload: FirstRunIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Create the first account and sign it in. Refused once any account exists, from another computer or in
    production without a setup link, and from another site (use ``recallspring create-owner`` or
    ``recallspring setup-link`` on the server)."""
    with_code = False
    if payload.setup_code is not None:
        limiter, key = _limiter(request), f"setup|{_client(request)}"
        if limiter.blocked(key):
            raise ApiError(429, "too_many_attempts", "Too many wrong setup links. Try again later.")
        if not setup_link.valid(payload.setup_code):
            limiter.record_failure(key)
            raise ApiError(
                403,
                "setup_link_invalid",
                "This setup link is not valid any more. Make a new one on the computer RecallSpring runs on: "
                "recallspring setup-link",
            )
        with_code = True
    refusal = _first_run_refusal(request, with_code)
    if refusal == "disabled":
        raise ApiError(403, "first_run_disabled", "Create the account with the command line on this server.")
    if refusal == "needs_code":
        raise ApiError(403, "setup_link_needed", "Open the setup link the install printed to create the account.")
    if refusal == "not_local" or _cross_site(request, same_origin_ok=with_code):
        raise ApiError(
            403, "first_run_not_local", "Open RecallSpring on this computer (http://127.0.0.1:4318) to set it up."
        )
    timezones.check(payload.timezone)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _FIRST_RUN_LOCK})
    if _has_users(db):
        raise ApiError(409, "already_set_up", "RecallSpring already has an account. Sign in instead.")
    user = User(
        username=fold_username(payload.username),
        password_hash=hash_password(payload.password),
        timezone=payload.timezone,
    )
    db.add(user)
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="user.created",
        target_type="user",
        target_id=user.id,
        details={"via": "setup_link" if with_code else "first_run", "timezone": payload.timezone},
    )
    response = _signed_in(db, user, request, 201)
    setup_link.clear()
    return response


# ---------------------------------------------------------------- invitations and sign-in links (ADR-016 §1)


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)


class InvitationRequestIn(PublicFormIn):
    pass


@router.post("/invitation-request", status_code=202)
def request_invitation(payload: InvitationRequestIn, request: Request, db: Session = Depends(get_db)) -> Response:
    invitation_requests.require_cloud()
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the invitation request form in RecallSpring itself.")
    limiter: LoginRateLimiter = request.app.state.invitation_request_limiter
    client = _client(request)
    limiter.sweep()
    if limiter.blocked(client):
        raise ApiError(429, "too_many_attempts", "Too many requests for invitations. Try again later.")
    browser_check.require(db, payload.check, "invitation_request")
    limiter.record_failure(client)
    if not payload.program():
        invitation_requests.submit(db, payload.email)
    db.commit()
    return JSONResponse({"accepted": True}, status_code=202, headers={"Cache-Control": "no-store"})


class NewAccountIn(BaseModel):
    """``adult`` and ``terms_version``: the two boxes, where this server has terms of use (services/terms.py)."""

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(min_length=12, max_length=256)
    timezone: str = Field(min_length=1, max_length=64)
    adult: bool = False
    terms_version: int | None = None

    def account(self) -> accounts.NewAccount:
        accepted = terms.check(self.adult, self.terms_version)
        return accounts.NewAccount(self.username, self.password, self.timezone, accepted)


class JoinIn(NewAccountIn):
    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)
    email_code: str | None = Field(default=None, min_length=6, max_length=12)


class SignUpEmailIn(PublicFormIn):
    """``token``: from the answer before, when the page asks for another code."""

    token: str | None = Field(default=None, max_length=accounts.MAX_CODE_CHARS)


class SignUpIn(NewAccountIn):
    token: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)
    email_code: str = Field(min_length=6, max_length=12)


class JoinEmailIn(PublicFormIn):
    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)


class NewPasswordIn(BaseModel):
    """``second_code`` or ``passkey``: the second step, for an account that has it on."""

    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)
    new_password: str = Field(min_length=12, max_length=256)
    second_code: str | None = Field(default=None, min_length=6, max_length=40)
    passkey: PasskeyFinishIn | None = None


def _link_view(db: Session, user: User | None, request: Request) -> dict[str, Any]:
    """What the page of a link for a new password needs: whose account, and the second step it asks for, if any."""
    if user is None:
        return {"valid": False, "username": None, "second_step": None}
    step = second_step.find(db, user.id)
    ways = second_step.ways(db, step, _rp(request)) if step is not None else None
    return {"valid": True, "username": user.username, "second_step": ways}


def _prove(db: Session, request: Request, payload: NewPasswordIn) -> Callable[[User], str | None]:
    """A link is only one step. Called with the account locked and before the link counts as used; refuses when the
    second step is on and missing or wrong. Returns what was given."""

    def prove(user: User) -> str | None:
        if second_step.find(db, user.id) is None:
            return None
        if payload.passkey is not None:
            _passkey_of(db, user, request.headers.get("origin"), "link", payload.passkey)
            return "passkey"
        if payload.second_code is None:
            raise second_step.needed()
        return second_step.check(db, user, payload.second_code, _second_limiter(request), _client(request))

    return prove


def _link_passkey_options(db: Session, user: User | None, request: Request) -> JSONResponse:
    if user is None:
        raise ApiError(403, "link_invalid", "This link no longer works.")
    origin = request.headers.get("origin")
    return _once(passkeys.authentication_options(origin, "link", db, user, client=_client(request)))


def _link_limit(request: Request, kind: str) -> tuple[LoginRateLimiter, str]:
    """Wrong codes are limited like failed sign-ins, per address."""
    limiter, key = _limiter(request), f"{kind}|{_client(request)}"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many wrong links. Try again later.")
    return limiter, key


@router.post("/invitation")
def invitation_status(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Whether an invitation link can still be used (the page shows the form or says why not). ``cloud``: a server
    for many learners, where the page says up front that RecallSpring works with the learner's own AI (ADR-016 §8).
    ``email``: whether the page asks for an address (addresses.join_needs)."""
    limiter, key = _link_limit(request, "invite")
    status = accounts.invitation_status(db, payload.code)
    if not status["valid"]:
        limiter.record_failure(key)
    return {**status, "cloud": status["valid"] and get_settings().deployment == "cloud"}


@router.post("/join/email", status_code=202)
def send_join_code(
    payload: JoinEmailIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Send a code to the address of the account about to be made. The answer is the same whether or not the
    address already has an account here; only its mailbox learns that."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the invitation link in RecallSpring itself.")
    limiter, key = _link_limit(request, "invite")
    try:
        invitation = accounts.open_invitation(db, payload.code)
    except ApiError:
        limiter.record_failure(key)
        raise
    browser_check.require(db, payload.check, "join")
    if not payload.program():
        addresses.start_join(db, invitation, payload.email)
    db.commit()
    background.add_task(mail.deliver)
    return JSONResponse({"sent": True}, status_code=202, headers={"Cache-Control": "no-store"})


@router.post("/mail-link")
def mail_link_status(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """What a link in a message would do. Opening it changes nothing (mail scanners open links): the page asks."""
    limiter, key = _link_limit(request, "mail-link")
    view = addresses.link_view(db, payload.code)
    if not view["valid"]:
        limiter.record_failure(key)
    return view


@router.post("/mail-link/use")
def use_mail_link(
    payload: CodeIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> dict[str, Any]:
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the link from the message in RecallSpring itself.")
    limiter, key = _link_limit(request, "mail-link")
    try:
        result = addresses.use_link(db, payload.code)
    except ApiError as exc:
        if exc.code == "mail_link_invalid":
            limiter.record_failure(key)
        raise
    db.commit()
    if result["cancelled"]:
        removal = result["purpose"] == "cancel_removal"
        background.add_task(alerts.send, "second_step_removal_stopped" if removal else "sign_in_link_cancelled")
    background.add_task(mail.deliver)
    return result


@router.post("/join", status_code=201, response_model=SessionOut)
def join(payload: JoinIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Make an account with an invitation and sign it in. Refused from another site."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the invitation link in RecallSpring itself.")
    limiter, key = _link_limit(request, "invite")
    try:
        user = accounts.join(db, payload.code, payload.account(), payload.email_code)
    except ApiError as exc:
        if exc.code == "invitation_invalid":
            limiter.record_failure(key)
        raise
    return _signed_in(db, user, request, 201, method="invitation")


@router.post("/sign-up/email", status_code=202)
def send_sign_up_code(
    payload: SignUpEmailIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Start making an account without an invitation: send a code to the address. The answer is the same whether or
    not the address already has an account here; only its mailbox learns that."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-up page in RecallSpring itself.")
    limiter: LoginRateLimiter = request.app.state.sign_up_limiter
    client = _client(request)
    limiter.sweep()
    if limiter.blocked(client):
        raise ApiError(429, "too_many_attempts", "Too many codes were asked for from here. Try again in an hour.")
    browser_check.require(db, payload.check, "sign_up")
    if payload.program():
        if not sign_up.open_now(db):
            raise ApiError(403, "sign_up_closed", "New accounts are closed right now.")
        token = payload.token or accounts.new_code()  # looks like the real answer; nothing was started or sent
    else:
        token = sign_up.send_code(db, payload.email, payload.token)
    db.commit()
    limiter.record_failure(client)  # every code that was sent counts; a mistyped address does not
    background.add_task(mail.deliver)
    return JSONResponse({"token": token}, status_code=202, headers={"Cache-Control": "no-store"})


@router.post("/sign-up", status_code=201, response_model=SessionOut)
def finish_sign_up(payload: SignUpIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Make the account with the code from the message and sign it in."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-up page in RecallSpring itself.")
    limiter, key = _link_limit(request, "sign-up")
    names: LoginRateLimiter = request.app.state.taken_name_limiter
    if names.blocked(_client(request)):
        raise ApiError(429, "too_many_attempts", "Too many sign-in names that are taken. Try again in an hour.")
    try:
        user = sign_up.finish(db, payload.token, payload.email_code, payload.account())
    except ApiError as exc:
        if exc.code in ("sign_up_expired", "mail_code_wrong", "mail_code_expired"):
            limiter.record_failure(key)
        elif exc.code == "username_taken":
            names.record_failure(_client(request))
        raise
    return _signed_in(db, user, request, 201, method="sign_up")


@router.post("/sign-in-link")
def sign_in_link_status(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Whether a sign-in link can still be used, and for which account (the page greets them by name)."""
    limiter, key = _link_limit(request, "sign-in-link")
    user = accounts.sign_in_link_user(db, payload.code)
    if user is None:
        limiter.record_failure(key)
    return _link_view(db, user, request)


@router.post("/sign-in-link/passkey/options")
def sign_in_link_passkey_options(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    _same_site(request)
    _link_limit(request, "sign-in-link")
    return _link_passkey_options(db, accounts.sign_in_link_user(db, payload.code), request)


@router.post("/sign-in-link/use", response_model=SessionOut)
def use_sign_in_link(
    payload: NewPasswordIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Choose a new password with a sign-in link, then sign in. Every other session of the account ends. The link does
    not stand in for the second step of two-step sign-in."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-in link in RecallSpring itself.")
    limiter, key = _link_limit(request, "sign-in-link")
    try:
        user, second = accounts.use_sign_in_link(db, payload.code, payload.new_password, _prove(db, request, payload))
    except ApiError as exc:
        if exc.code == "sign_in_link_invalid":
            limiter.record_failure(key)
        raise
    request.app.state.account_limiter.reset(user.username)  # the new password works at once (ADR-016 §10)
    background.add_task(mail.deliver)
    return _signed_in(db, user, request, method="sign_in_link", second=second)


# ---------------------------------------------------------------- forgotten password (services/new_password.py)


@router.post("/forgot-password", status_code=202)
def forgot_password(
    payload: PublicFormIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Ask for a link to choose a new password. The answer is always the same and comes before the work, so it never
    says whether the address has an account."""
    mail.require_ready()
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-in page in RecallSpring itself.")
    limiter: LoginRateLimiter = request.app.state.forgot_password_limiter
    client = _client(request)
    if limiter.blocked(client):
        raise ApiError(429, "too_many_attempts", "Too many requests from here. Try again in an hour.")
    address = mail.check_address(payload.email)
    browser_check.require(db, payload.check, "forgot_password")
    db.commit()
    limiter.record_failure(client)
    if not payload.program():
        background.add_task(new_password.send_link, address)
    return JSONResponse({"accepted": True}, status_code=202, headers={"Cache-Control": "no-store"})


@router.post("/new-password")
def new_password_status(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Whether a link from the message can still be used, and for which account. Opening it changes nothing."""
    limiter, key = _link_limit(request, "new-password")
    user = new_password.link_user(db, payload.code)
    if user is None:
        limiter.record_failure(key)
    return _link_view(db, user, request)


@router.post("/new-password/passkey/options")
def new_password_passkey_options(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    _same_site(request)
    _link_limit(request, "new-password")
    return _link_passkey_options(db, new_password.link_user(db, payload.code), request)


@router.post("/new-password/use", response_model=SessionOut)
def use_new_password_link(
    payload: NewPasswordIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Choose a new password with the link from the message, then sign in. Every other session ends."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the link from the message in RecallSpring itself.")
    limiter, key = _link_limit(request, "new-password")
    try:
        user, second = new_password.use_link(db, payload.code, payload.new_password, _prove(db, request, payload))
    except ApiError as exc:
        if exc.code == "password_link_invalid":
            limiter.record_failure(key)
        raise
    request.app.state.account_limiter.reset(user.username)
    background.add_task(mail.deliver)
    return _signed_in(db, user, request, method="email_link", confirmed=True, second=second)
