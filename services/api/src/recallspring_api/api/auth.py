from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import exists, select, text, update
from sqlalchemy.orm import Session

from .. import clock, setup_link
from ..config import get_settings
from ..db import get_db
from ..deps import Ctx, csrf_ctx, current_ctx
from ..errors import ApiError
from ..models import AuthSession, User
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
    invitation_requests,
    mail,
    new_password,
    oauth,
    passkeys,
    timezones,
)
from ..services.events import audit
from ..services.operators import refuse_suspended

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=SessionOut)
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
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
) -> JSONResponse:
    """Start a session for ``user`` (audited) and set its cookies. Over HTTPS (also behind a trusted proxy that says
    so) the cookies are always Secure, even where RS_COOKIE_SECURE is off for http://127.0.0.1 (Docker).
    ``confirmed``: they chose the password just now, so it is them for the usual 5 minutes."""
    refuse_suspended(user)  # every way of signing in ends here (password, passkey, first run)
    settings = get_settings()
    secure = settings.cookie_secure or request.url.scheme == "https"
    token, csrf, session = create_session(db, user, settings.session_ttl_hours)
    if confirmed:
        session.confirmed_at = clock.now()
    audit(db, actor_id=user.id, action="auth.login", details={"method": method} if method != "password" else None)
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
    return response


@router.post("/logout", status_code=204)
def logout(ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> Response:
    session = db.merge(ctx.session)
    session.revoked_at = clock.now()
    audit(db, actor_id=ctx.user.id, action="auth.logout", request_id=ctx.request_id)
    db.commit()
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return response


@router.get("/session", response_model=SessionOut)
def session_info(ctx: Ctx = Depends(current_ctx)) -> SessionOut:
    return SessionOut(user=UserOut.model_validate(ctx.user), expires_at=ctx.session.expires_at)


# ---------------------------------------------------------------- passkeys and password (docs/08 -> Passkeys)


class PasskeyFinishIn(BaseModel):
    challenge_id: str = Field(min_length=8, max_length=64)
    credential: dict[str, Any]


class ConfirmIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class PasswordIn(BaseModel):
    """The current password, or a passkey used for exactly this (``/auth/confirm/passkey/options``) by a learner who
    forgot it."""

    current_password: str | None = Field(default=None, min_length=1, max_length=1024)
    passkey: PasskeyFinishIn | None = None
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
    }


# ---------------------------------------------------------------- the e-mail address (services/addresses.py)


class EmailIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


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
    return _signed_in(db, user, request, method="passkey")


@router.post("/confirm")
def confirm_password(
    payload: ConfirmIn, request: Request, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """ "Confirm it is you" with the password: adding and removing passkeys are allowed for 5 minutes."""
    limiter, key = _limiter(request), f"{_client(request)}|{ctx.user.username}"
    if limiter.blocked(key):
        raise ApiError(429, "too_many_attempts", "Too many failed attempts. Try again later.")
    if not verify_password(ctx.user.password_hash, payload.password):
        limiter.record_failure(key)
        raise ApiError(401, "invalid_credentials", "That password is not right.")
    limiter.reset(key)
    session = _session(db, ctx)
    session.confirmed_at = clock.now()
    db.commit()
    return _sign_in_view(db, Ctx(user=ctx.user, session=session, request_id=ctx.request_id))


@router.post("/confirm/passkey/options")
def confirm_passkey_options(
    ctx: Ctx = Depends(csrf_ctx), origin: str | None = Header(default=None), db: Session = Depends(get_db)
) -> JSONResponse:
    body = passkeys.authentication_options(origin, "confirm", db, ctx.user, ctx.session)
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/confirm/passkey")
def confirm_passkey(
    payload: PasskeyFinishIn,
    request: Request,
    ctx: Ctx = Depends(csrf_ctx),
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
    session = _session(db, ctx)
    session.confirmed_at = clock.now()
    db.commit()
    return _sign_in_view(db, Ctx(user=ctx.user, session=session, request_id=ctx.request_id))


@router.get("/passkeys")
def list_passkeys(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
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
    }


@router.get("/setup")
def setup_status(request: Request, db: Session = Depends(get_db)) -> dict[str, object]:
    """Whether this install still needs its first account, whether this browser may create it, and whether a
    visitor without an account may ask for an invitation (Cloud only, 2026-12-17). ``password_by_email``: whether
    this server can send a link to someone who forgot their password."""
    needs = not _has_users(db)
    return {
        "needs_setup": needs,
        "refusal": _first_run_refusal(request) if needs else None,
        "invitation_requests": get_settings().deployment == "cloud",
        "password_by_email": not needs and mail.ready(),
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


class InvitationRequestIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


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
    limiter.record_failure(client)
    invitation_requests.submit(db, payload.email)
    db.commit()
    return JSONResponse({"accepted": True}, status_code=202, headers={"Cache-Control": "no-store"})


class JoinIn(BaseModel):
    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._@-]+$")
    password: str = Field(min_length=12, max_length=256)
    timezone: str = Field(min_length=1, max_length=64)
    email_code: str | None = Field(default=None, min_length=6, max_length=12)


class JoinEmailIn(BaseModel):
    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)
    email: str = Field(min_length=3, max_length=254)


class NewPasswordIn(BaseModel):
    code: str = Field(min_length=1, max_length=accounts.MAX_CODE_CHARS)
    new_password: str = Field(min_length=12, max_length=256)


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
        background.add_task(alerts.send, "sign_in_link_cancelled")
    background.add_task(mail.deliver)
    return result


@router.post("/join", status_code=201, response_model=SessionOut)
def join(payload: JoinIn, request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Make an account with an invitation and sign it in. Refused from another site."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the invitation link in RecallSpring itself.")
    limiter, key = _link_limit(request, "invite")
    try:
        user = accounts.join(db, payload.code, payload.username, payload.password, payload.timezone, payload.email_code)
    except ApiError as exc:
        if exc.code == "invitation_invalid":
            limiter.record_failure(key)
        raise
    return _signed_in(db, user, request, 201, method="invitation")


@router.post("/sign-in-link")
def sign_in_link_status(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Whether a sign-in link can still be used, and for which account (the page greets them by name)."""
    limiter, key = _link_limit(request, "sign-in-link")
    user = accounts.sign_in_link_user(db, payload.code)
    if user is None:
        limiter.record_failure(key)
        return {"valid": False, "username": None}
    return {"valid": True, "username": user.username}


@router.post("/sign-in-link/use", response_model=SessionOut)
def use_sign_in_link(
    payload: NewPasswordIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Choose a new password with a sign-in link, then sign in. Every other session of the account ends."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-in link in RecallSpring itself.")
    limiter, key = _link_limit(request, "sign-in-link")
    try:
        user = accounts.use_sign_in_link(db, payload.code, payload.new_password)
    except ApiError as exc:
        if exc.code == "sign_in_link_invalid":
            limiter.record_failure(key)
        raise
    request.app.state.account_limiter.reset(user.username)  # the new password works at once (ADR-016 §10)
    background.add_task(mail.deliver)
    return _signed_in(db, user, request, method="sign_in_link")


# ---------------------------------------------------------------- forgotten password (services/new_password.py)


@router.post("/forgot-password", status_code=202)
def forgot_password(payload: EmailIn, request: Request, background: BackgroundTasks) -> JSONResponse:
    """Ask for a link to choose a new password. The answer is always the same and comes before the work, so it never
    says whether the address has an account."""
    mail.require_ready()
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the sign-in page in RecallSpring itself.")
    limiter: LoginRateLimiter = request.app.state.forgot_password_limiter
    client = _client(request)
    if limiter.blocked(client):
        raise ApiError(429, "too_many_attempts", "Too many requests from here. Try again in an hour.")
    limiter.record_failure(client)
    background.add_task(new_password.send_link, mail.check_address(payload.email))
    return JSONResponse({"accepted": True}, status_code=202, headers={"Cache-Control": "no-store"})


@router.post("/new-password")
def new_password_status(payload: CodeIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Whether a link from the message can still be used, and for which account. Opening it changes nothing."""
    limiter, key = _link_limit(request, "new-password")
    user = new_password.link_user(db, payload.code)
    if user is None:
        limiter.record_failure(key)
        return {"valid": False, "username": None}
    return {"valid": True, "username": user.username}


@router.post("/new-password/use", response_model=SessionOut)
def use_new_password_link(
    payload: NewPasswordIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
) -> JSONResponse:
    """Choose a new password with the link from the message, then sign in. Every other session ends."""
    if _cross_site(request, same_origin_ok=True):
        raise ApiError(403, "cross_site", "Open the link from the message in RecallSpring itself.")
    limiter, key = _link_limit(request, "new-password")
    try:
        user = new_password.use_link(db, payload.code, payload.new_password)
    except ApiError:
        limiter.record_failure(key)
        raise
    request.app.state.account_limiter.reset(user.username)
    background.add_task(mail.deliver)
    return _signed_in(db, user, request, method="email_link", confirmed=True)
