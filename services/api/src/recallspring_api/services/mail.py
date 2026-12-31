"""E-mail from RecallSpring (ADR-016 §1, 2026-12-18): codes that confirm an address, invitations, and notices about an
account's sign-in. Nothing else: no news, no study reminders, no course names, no tracking; plain text only.

Any SMTP server works (``RS_SMTP_*``), so the provider can be changed without touching the code. Without it nothing
is sent and everything works as before. Links need ``RS_REMOTE_URL``, the address learners open.

A message is written to ``mail_messages`` in the same transaction as what it is about, then sent by the API right
after the answer, or by the worker when that fails (``deliver``; a row lock keeps the two apart). Once it was sent or
given up, its address and text are wiped; the row (kind and times) goes after 7 days. The connection is encrypted and
the server's certificate checked, always when there is a password.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
import threading
import uuid
from datetime import datetime, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from .. import clock
from ..config import Settings, get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import Invitation, MailCode, MailMessage

log = logging.getLogger(__name__)

KEEP = timedelta(days=7)
CODES_KEEP = timedelta(days=1)  # the limits per address look a day back; an old address goes soon after its undo ends
TIMEOUT = 15.0
RETRY_AFTER = [timedelta(minutes=m) for m in (1, 5, 15, 60, 240)]  # then it is given up
BATCH = 25
# Anybody can cause these without signing in; the kinds of message start with them.
PASSWORD_LINK = "password_link"
SIGN_UP = "sign_up"
_ONE_AT_A_TIME = threading.Lock()  # in this process; a mail server that hangs holds one thread, not many
TELL_AFTER = 3  # failed tries of one message before the operator's phone gets an alert (alerts.py)


# ---------------------------------------------------------------- addresses and settings


def check_address(raw: str) -> str:
    """The address as typed (outer spaces off), or 422. ASCII only, so it can never carry another header."""
    email = raw.strip()
    bad = ApiError(422, "email_invalid", "Enter a valid email address.")
    if not email or len(email) > 254 or any(not 33 <= ord(char) <= 126 for char in email):
        raise bad
    try:
        address = Address(addr_spec=email)
    except (HeaderParseError, ValueError, IndexError):
        raise bad from None
    if not address.username or "." not in address.domain:
        raise bad
    return email


def problem() -> str | None:
    """What is missing before e-mail can be sent, or None. ``off``: not set up at all."""
    s = get_settings()
    if not s.smtp_host and not s.mail_from:
        return "off"
    if not s.smtp_host:
        return "Set RS_SMTP_HOST."
    if not s.mail_from:
        return "Set RS_MAIL_FROM, the address the messages come from."
    if not s.remote_url:
        return "Set RS_REMOTE_URL, the address learners open: links in messages lead there."
    return None


def ready() -> bool:
    return problem() is None


def required() -> bool:
    """New accounts on a server for many learners need a confirmed address (ADR-016 §1)."""
    return ready() and get_settings().deployment == "cloud"


def require_ready() -> None:
    if not ready():
        raise ApiError(409, "mail_not_set", "This RecallSpring does not send e-mail.")


def link(path: str, name: str, code: str) -> str:
    """A link into the app. The code travels after ``#``, so it reaches no server or proxy log."""
    return f"{get_settings().remote_url}{path}#{name}={code}"


# ---------------------------------------------------------------- the messages waiting to be sent


def _today(db: Session, now: datetime) -> int:
    since = now - timedelta(days=1)
    return int(db.scalar(select(func.count(MailMessage.id)).where(MailMessage.created_at > since)) or 0)


def share() -> int:
    """What links for forgotten passwords may take of the day's limit, and codes for sign-up as well, so that nobody
    can use up what the other, invitations and notices need."""
    return max(1, get_settings().mail_daily_limit // 3)


def _today_of(db: Session, start: str) -> int:
    since = clock.now() - timedelta(days=1)
    mine = MailMessage.kind.startswith(start, autoescape=True)
    return int(db.scalar(select(func.count(MailMessage.id)).where(MailMessage.created_at > since, mine)) or 0)


def password_links_today(db: Session) -> int:
    return _today_of(db, PASSWORD_LINK)


def sign_up_codes_today(db: Session) -> int:
    return _today_of(db, SIGN_UP)


def enqueue(
    db: Session,
    kind: str,
    to: str,
    subject: str,
    paragraphs: list[str],
    *,
    user_id: uuid.UUID | None = None,
    invitation_id: uuid.UUID | None = None,
    expires_at: datetime | None = None,
    notice: bool = False,
) -> bool:
    """Write one message. ``notice``: about something that already happened; it is never a reason to refuse it, so
    over the day's limit it still goes out up to twice the limit and is then left out (and logged)."""
    if not ready():
        return False
    now, limit = clock.now(), get_settings().mail_daily_limit
    used = _today(db, now)
    if used >= (2 * limit if notice else limit):
        log.warning("e-mail %s not sent: the day's limit of %s messages is reached", kind, limit)
        if notice:
            return False
        raise ApiError(503, "mail_busy", "Too many messages were sent today. Please try again tomorrow.")
    db.add(
        MailMessage(
            kind=kind,
            user_id=user_id,
            invitation_id=invitation_id,
            to_email=to,
            subject=subject,
            body="\n\n".join([*paragraphs, _footer()]) + "\n",
            created_at=now,
            next_try_at=now,
            expires_at=expires_at,
        )
    )
    db.flush()
    return True


def _footer() -> str:
    s = get_settings()
    who = f" It is run by {s.operator_name}." if s.operator_name else ""
    contact = f"\nQuestions: {s.operator_contact}" if s.operator_contact else ""
    return (
        f"-- \nRecallSpring at {s.remote_url}.{who}{contact}\n"
        "RecallSpring writes only about your account and invitations. It never asks for your password by email."
    )


# ---------------------------------------------------------------- sending


def _connect(s: Settings) -> smtplib.SMTP:
    assert s.smtp_host is not None
    context = ssl.create_default_context()
    if s.smtp_security == "tls":
        server: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=TIMEOUT)
    try:
        if s.smtp_security == "starttls":
            server.starttls(context=context)  # raises when the server does not offer it: never sent in the clear
        if s.smtp_username and s.smtp_password:
            server.login(s.smtp_username, s.smtp_password.get_secret_value())
    except BaseException:
        server.close()
        raise
    return server


def _message(s: Settings, to: str, subject: str, body: str) -> EmailMessage:
    assert s.mail_from is not None
    m = EmailMessage()
    m["From"] = Address("RecallSpring", addr_spec=s.mail_from)
    m["To"] = Address(addr_spec=to)
    m["Subject"] = subject
    m["Date"] = format_datetime(clock.now())
    m["Message-ID"] = make_msgid(domain=s.mail_from.rsplit("@", 1)[1])
    m["Auto-Submitted"] = "auto-generated"  # no out-of-office answers
    if s.operator_contact and "@" in s.operator_contact and not s.operator_contact.startswith("https://"):
        m["Reply-To"] = s.operator_contact
    m.set_content(body)
    return m


def send_now(to: str, subject: str, body: str) -> None:
    """One message over SMTP; raises what smtplib raises. Tests put a fake here."""
    s = get_settings()
    server = _connect(s)
    try:
        server.send_message(_message(s, to, subject, body))
    finally:
        try:
            server.quit()
        except (smtplib.SMTPException, OSError):
            pass


def _refused_for_good(exc: Exception) -> bool:
    """The server will never take this message for this address (5xx), so trying again is pointless."""
    return isinstance(exc, smtplib.SMTPRecipientsRefused) and all(c >= 500 for c, _ in exc.recipients.values())


def _wipe(row: MailMessage) -> None:
    row.to_email = row.body = None


def deliver() -> int:
    """Send what is due, one transaction a message. Never raises; returns how many were sent. Stops at the first
    sign that the mail server itself is the problem; the worker tries again in half a minute."""
    sent = 0
    if not ready() or not _ONE_AT_A_TIME.acquire(blocking=False):
        return sent
    try:
        for _ in range(BATCH):
            result = _deliver_one()
            if result is None:
                break
            sent += result
    except Exception:  # noqa: BLE001 - sending must never break what asked for it
        log.exception("e-mail could not be sent")
    finally:
        _ONE_AT_A_TIME.release()
    return sent


def _deliver_one() -> int | None:
    """1: sent, 0: this one was not, None: nothing more to do now."""
    with new_session() as db:
        now = clock.now()
        row = db.scalar(
            select(MailMessage)
            .where(MailMessage.sent_at.is_(None), MailMessage.failed_at.is_(None), MailMessage.next_try_at <= now)
            .order_by(MailMessage.created_at, MailMessage.id)
            .limit(1)
            .with_for_update(skip_locked=True)  # the API and the worker never send the same one
        )
        if row is None:
            return None
        if row.to_email is None or row.body is None or (row.expires_at is not None and row.expires_at <= now):
            row.failed_at = now
            _wipe(row)
            db.commit()
            return 0
        try:
            send_now(row.to_email, row.subject, row.body)
        except (smtplib.SMTPException, OSError) as exc:
            # The kind of error only: an SMTP answer can quote the address.
            log.warning("e-mail %s (%s) not sent, try %s: %s", row.id, row.kind, row.attempts + 1, type(exc).__name__)
            row.attempts += 1
            about_this_one = isinstance(exc, smtplib.SMTPRecipientsRefused | smtplib.SMTPDataError)
            if _refused_for_good(exc) or row.attempts > len(RETRY_AFTER):
                row.failed_at = now
                _wipe(row)
            else:
                row.next_try_at = now + RETRY_AFTER[row.attempts - 1]
            db.commit()
            return 0 if about_this_one else None
        row.sent_at = now
        _wipe(row)
        db.commit()
        return 1


def trouble(db: Session) -> str | None:
    """For the operator's phone: e-mail does not go out, or the day's limit is reached."""
    if not ready():
        return None
    if limit_reached(db):
        return "Today's limit of email messages is reached; codes and invitations wait until tomorrow."
    if password_links_today(db) >= share():
        return "Today's share of email for forgotten passwords is used up. Someone may be asking for them in bulk."
    return "Email cannot be sent." if stuck(db) else None


def limit_reached(db: Session) -> bool:
    return _today(db, clock.now()) >= get_settings().mail_daily_limit


def stuck(db: Session, span: timedelta = timedelta(days=1)) -> bool:
    """A message written within ``span`` was tried several times and nothing has gone out since it was written. One
    address that takes no messages is therefore not a mail server that does not work."""
    tried = db.scalar(
        select(func.max(MailMessage.created_at)).where(
            MailMessage.sent_at.is_(None),
            MailMessage.attempts >= TELL_AFTER,
            MailMessage.created_at > clock.now() - span,
        )
    )
    last = db.scalar(select(func.max(MailMessage.sent_at)))
    return tried is not None and (last is None or last < tried)


def expire() -> None:
    """The worker's round: old rows go, and the address of an invitation that can no longer be used is wiped. The
    operator's note stays only while the account it made is here: it tells the operator whose account that is."""
    now = clock.now()
    with new_session() as db:
        db.execute(delete(MailMessage).where(MailMessage.created_at <= now - KEEP))
        db.execute(delete(MailCode).where(MailCode.expires_at <= now - CODES_KEEP))
        db.execute(
            update(Invitation)
            .where(
                Invitation.email.isnot(None),
                or_(Invitation.expires_at <= now, Invitation.used_at.isnot(None), Invitation.withdrawn_at.isnot(None)),
            )
            .values(email=None)
        )
        db.execute(
            update(Invitation)
            .where(
                Invitation.note.isnot(None),
                Invitation.used_by.is_(None),
                or_(Invitation.expires_at <= now, Invitation.used_at.isnot(None), Invitation.withdrawn_at.isnot(None)),
            )
            .values(note=None)
        )
        db.commit()


# ---------------------------------------------------------------- for the operator


def view(db: Session, operator_email: str | None) -> dict[str, Any]:
    """Settings › Server › E-mail: whether it works, in numbers; never an address of a learner."""
    s, now = get_settings(), clock.now()
    since = now - timedelta(days=1)
    missing = problem()

    def count(*where: Any) -> int:
        return int(db.scalar(select(func.count(MailMessage.id)).where(*where)) or 0)

    waiting = (MailMessage.sent_at.is_(None), MailMessage.failed_at.is_(None))
    return {
        "set": missing is None,
        "problem": None if missing in (None, "off") else missing,
        "from": s.mail_from,
        "host": s.smtp_host,
        "sent_today": count(MailMessage.sent_at > since),
        "waiting": count(*waiting),
        "late": count(*waiting, MailMessage.attempts > 0),
        "failed_today": count(MailMessage.failed_at > since),
        "limit": s.mail_daily_limit,
        "test_to_you": operator_email is not None,
    }


def why_not(exc: Exception) -> str:
    """What the operator can do about a failed test, without quoting the server's answer."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "The mail server refused the user name or password (RS_SMTP_USERNAME, RS_SMTP_PASSWORD)."
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return "The mail server does not offer encryption on this port. Check RS_SMTP_PORT and RS_SMTP_SECURITY."
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "The mail server refused the address in RS_MAIL_FROM. Check that its domain is confirmed there."
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the address the test was sent to."
    if isinstance(exc, ssl.SSLError):
        return "The mail server's certificate or encryption was not accepted. Check RS_SMTP_HOST and RS_SMTP_SECURITY."
    if isinstance(exc, smtplib.SMTPException):
        return "The mail server did not accept the message."
    return "The mail server cannot be reached. Check RS_SMTP_HOST and RS_SMTP_PORT."


def send_test(to: str) -> None:
    require_ready()
    body = "This is a test from RecallSpring. Email works.\n\n" + _footer() + "\n"
    try:
        send_now(to, "Test from RecallSpring", body)
    except (smtplib.SMTPException, OSError) as exc:
        log.warning("test e-mail not sent: %s", type(exc).__name__)
        raise ApiError(502, "mail_not_delivered", why_not(exc)) from None
