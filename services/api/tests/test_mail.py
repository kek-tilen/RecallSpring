"""E-mail (ADR-016 §1, 2026-12-18): confirmed addresses, invitations and notices by e-mail, and sending itself. No test
talks to a mail server: ``send_now`` or smtplib is replaced."""

from __future__ import annotations

import re
import smtplib
import ssl
import uuid
from collections.abc import Iterator
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, text

from recallspring_api import cli, clock
from recallspring_api.config import Settings, get_settings
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, Invitation, InvitationRequest, MailCode, MailMessage, User
from recallspring_api.services import addresses, alerts, mail, purge, removed

from .conftest import PASSWORD, SUSPEND, Api, FrozenClock
from .test_invitations import NEW_PASSWORD, _learner, _sign_in_link

SITE = "https://study.example.org"


class Box:
    """What was sent, as (to, subject, body); ``fail`` raises instead."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail: Exception | None = None

    def __call__(self, to: str, subject: str, body: str) -> None:
        if self.fail is not None:
            raise self.fail
        self.sent.append((to, subject, body))

    def to(self, address: str) -> list[tuple[str, str]]:
        return [(subject, body) for who, subject, body in self.sent if who == address]

    def code(self, address: str) -> str:
        found = re.search(r"Your code is (\d{6})", self.to(address)[-1][1])
        assert found
        return found[1]

    def link(self, address: str, path: str) -> str:
        found = re.search(rf"{re.escape(SITE + path)}#\w+=([\w-]+)", self.to(address)[-1][1])
        assert found
        return found[1]


@pytest.fixture
def box(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Box]:  # type: ignore[no-untyped-def]
    for name, value in {
        "smtp_host": "smtp.example.org",
        "mail_from": "account@mail.example.org",
        "remote_url": SITE,
        "deployment": "cloud",
        "mail_daily_limit": 300,
    }.items():
        monkeypatch.setattr(settings, name, value)
    b = Box()
    monkeypatch.setattr(mail, "send_now", b)
    yield b


def _invite(api: Api, **body: Any) -> dict[str, Any]:
    r = api.post("/server/invitations", body)
    assert r.status_code == 201, r.text
    return r.json()


def _delete_address(api: Api) -> Any:
    return api.client.delete("/api/v1/auth/email", headers=api.headers()).json()


def _visitor() -> TestClient:
    return TestClient(create_app())


def _post(c: TestClient, path: str, **body: Any) -> Any:
    return c.post(f"/api/v1{path}", json=body)


def _join(c: TestClient, code: str, name: str = "ana", **more: Any) -> Any:
    body = {"code": code, "username": name, "password": NEW_PASSWORD, "timezone": "Europe/Ljubljana", **more}
    return _post(c, "/auth/join", **body)


def _user(name: str) -> User:
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == name))
        assert user is not None
        return user


def _set_address(api: Api, box: Box, address: str) -> Any:
    assert api.post("/auth/email", {"email": address}).status_code == 200
    r = api.post("/auth/email/confirm", {"code": box.code(address)})
    assert r.status_code == 200, r.text
    return r.json()["email"]


def _ana(box: Box, address: str = "ana@example.org") -> tuple[TestClient, Api, User]:
    c, api, user = _learner("ana")
    assert api.post("/auth/confirm", {"password": PASSWORD}).status_code == 200
    _set_address(api, box, address)
    box.sent.clear()
    return c, api, user


# ---------------------------------------------------------------- without e-mail nothing changes


def test_without_a_mail_server_everything_works_as_before(owner_api: Api) -> None:
    view = owner_api.get("/auth/passkeys").json()["email"]
    assert view == {
        "offered": False,
        "required": False,
        "address": None,
        "confirmed_at": None,
        "pending": None,
        "put_back": False,
    }
    assert owner_api.get("/server").json()["mail"]["set"] is False
    code = _invite(owner_api, note="Ana")["code"]
    c = _visitor()
    assert _post(c, "/auth/invitation", code=code).json() == {
        "valid": True,
        "cloud": False,
        "email": "none",
        "address": None,
    }
    assert _join(c, code).status_code == 201
    r = owner_api.post("/server/invitations", {"email": "ana@example.org"})
    assert r.status_code == 409 and r.json()["code"] == "mail_not_set"
    owner_api.post("/auth/confirm", {"password": PASSWORD})
    assert owner_api.post("/auth/email", {"email": "o@example.org"}).json()["code"] == "mail_not_set"
    with new_session() as db:
        assert db.scalar(select(func.count(MailMessage.id))) == 0


def test_a_self_hosted_server_offers_an_address_but_does_not_need_one(
    owner_api: Api, box: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "deployment", "self_hosted")
    c = _visitor()
    code = _invite(owner_api)["code"]
    assert _post(c, "/auth/invitation", code=code).json()["email"] == "none"
    assert _join(c, code).status_code == 201
    assert not [i for i in owner_api.get("/dashboard").json()["attention"] if i["kind"] == "email"]
    owner_api.post("/auth/confirm", {"password": PASSWORD})
    assert _set_address(owner_api, box, "me@example.org")["address"] == "me@example.org"
    assert _delete_address(owner_api)["email"]["address"] is None
    assert "was removed" in box.to("me@example.org")[-1][1]


# ---------------------------------------------------------------- joining


def test_joining_with_a_shared_link_needs_a_confirmed_address(owner_api: Api, box: Box) -> None:
    code, c = _invite(owner_api, note="Ana")["code"], _visitor()
    assert _post(c, "/auth/invitation", code=code).json()["email"] == "code"
    refused = _join(c, code)
    assert refused.status_code == 422 and refused.json()["code"] == "mail_code_needed"
    assert _post(c, "/auth/join/email", code=code, email="not an address").status_code == 422
    assert _post(c, "/auth/join/email", code=code, email="Ana@Example.org").json() == {"sent": True}
    assert _join(c, code, email_code="000000" if box.code("Ana@Example.org") != "000000" else "111111").json()[
        "code"
    ] == ("mail_code_wrong")
    digits = box.code("Ana@Example.org")
    assert _join(c, code, email_code=f"{digits[:3]} {digits[3:]}").status_code == 201
    user = _user("ana")
    assert user.email == "Ana@Example.org" and user.email_confirmed_at is not None
    assert _join(_visitor(), code, "ana2", email_code=digits).json()["code"] == "invitation_invalid"


def test_the_answer_never_says_that_an_address_has_an_account(owner_api: Api, box: Box) -> None:
    _ana(box)
    code, c = _invite(owner_api)["code"], _visitor()
    taken = _post(c, "/auth/join/email", code=code, email="ANA@example.org")
    free = _post(c, "/auth/join/email", code=code, email="new@example.org")
    assert (taken.status_code, taken.json()) == (free.status_code, free.json()) == (202, {"sent": True})
    subject, body = box.to("ANA@example.org")[-1]
    assert "already has a RecallSpring account" in subject and "Your code" not in body


def test_codes_run_out(owner_api: Api, box: Box, frozen: FrozenClock) -> None:
    code, c = _invite(owner_api)["code"], _visitor()
    _post(c, "/auth/join/email", code=code, email="ana@example.org")
    good = box.code("ana@example.org")
    wrong = "000000" if good != "000000" else "111111"
    answers = [_join(c, code, email_code=wrong).json()["code"] for _ in range(5)]
    assert answers == ["mail_code_wrong"] * 4 + ["mail_code_expired"]
    assert _join(c, code, email_code=good).json()["code"] == "mail_code_expired"  # the right one is too late now
    _post(c, "/auth/join/email", code=code, email="ana@example.org")
    frozen.advance(minutes=31)
    assert _join(c, code, email_code=box.code("ana@example.org")).json()["code"] == "mail_code_expired"
    # A new code ends the one before it.
    _post(c, "/auth/join/email", code=code, email="ana@example.org")
    old = box.code("ana@example.org")
    frozen.advance(minutes=61)
    _post(c, "/auth/join/email", code=code, email="ana@example.org")
    if (new := box.code("ana@example.org")) != old:
        assert _join(c, code, email_code=old).json()["code"] == "mail_code_wrong"
    assert _join(c, code, email_code=new).status_code == 201


def test_codes_are_limited_per_address_and_per_invitation(owner_api: Api, box: Box) -> None:
    first, second, c = _invite(owner_api)["code"], _invite(owner_api)["code"], _visitor()
    for _ in range(3):
        assert _post(c, "/auth/join/email", code=first, email="ana@example.org").status_code == 202
    other = _post(c, "/auth/join/email", code=second, email="Ana@example.org")
    assert other.status_code == 429 and other.json()["code"] == "too_many_codes"
    for n in range(3):
        assert _post(c, "/auth/join/email", code=first, email=f"a{n}@example.org").status_code == 202
    assert _post(c, "/auth/join/email", code=first, email="a9@example.org").status_code == 429
    assert len(box.sent) == 6


def test_join_codes_need_a_real_invitation_and_our_own_page(owner_api: Api, box: Box) -> None:
    c = _visitor()
    assert _post(c, "/auth/join/email", code="nothing", email="a@example.org").status_code == 403
    code = _invite(owner_api)["code"]
    r = c.post(
        "/api/v1/auth/join/email",
        json={"code": code, "email": "a@example.org"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r.status_code == 403 and box.sent == []


def test_an_invitation_by_email_confirms_the_address(owner_api: Api, box: Box) -> None:
    key = uuid.uuid4()
    made = owner_api.post("/server/invitations", {"email": "ana@example.org", "note": "Ana"}, key=key).json()
    assert made["code"] is None and made["email"] == "ana@example.org"  # the operator never sees the link
    replay = owner_api.post("/server/invitations", {"email": "ana@example.org", "note": "Ana"}, key=key).json()
    assert replay["email"] is None and len(box.sent) == 1
    assert owner_api.get("/server/invitations").json()["items"][0]["mail"] == "sent"
    code, c = box.link("ana@example.org", "/join"), _visitor()
    status = _post(c, "/auth/invitation", code=code).json()
    assert (status["email"], status["address"]) == ("known", "ana@example.org")
    assert _post(c, "/auth/join/email", code=code, email="x@example.org").json()["code"] == "address_known"
    assert _join(c, code).status_code == 201
    assert _user("ana").email == "ana@example.org"
    with new_session() as db:
        assert db.scalar(select(Invitation.email)) is None  # kept with the account only
        details = [str(d) for d in db.scalars(select(AuditEvent.details))]
    assert not any("example.org" in d for d in details)


def test_an_invitation_to_someone_who_is_here_makes_no_second_account(owner_api: Api, box: Box) -> None:
    _ana(box)
    _invite(owner_api, email="Ana@example.org")
    r = _join(_visitor(), box.link("Ana@example.org", "/join"), "ana2")
    assert r.status_code == 409 and r.json()["code"] == "email_in_use"


def test_answering_a_request_sends_the_link_and_removes_it(owner_api: Api, box: Box) -> None:
    assert _post(_visitor(), "/auth/invitation-request", email="new@example.org").status_code == 202
    item = owner_api.get("/server/invitation-requests").json()["items"][0]
    _invite(owner_api, email=item["email"], request_id=item["id"])
    assert owner_api.get("/server/invitation-requests").json()["items"] == []
    assert len(box.to("new@example.org")) == 1
    with new_session() as db:
        assert db.scalar(select(func.count(InvitationRequest.id))) == 0
    _stays_away_after_a_restore(item["id"], item["email"])


def _stays_away_after_a_restore(request_id: str, email: str) -> None:
    with new_session() as db:  # as after restoring a backup from before
        db.add(InvitationRequest(id=uuid.UUID(request_id), email=email))
        db.commit()
    assert removed.apply() == {"invitation_requests": 1}
    with new_session() as db:
        assert db.scalar(select(func.count(InvitationRequest.id))) == 0


def test_a_removed_request_stays_removed_after_a_restore(owner_api: Api, box: Box) -> None:
    assert _post(_visitor(), "/auth/invitation-request", email="new@example.org").status_code == 202
    item = owner_api.get("/server/invitation-requests").json()["items"][0]
    r = owner_api.client.delete(f"/api/v1/server/invitation-requests/{item['id']}", headers=owner_api.headers())
    assert r.status_code == 204
    _stays_away_after_a_restore(item["id"], item["email"])


def test_the_message_says_where_the_address_came_from(
    owner_api: Api, box: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "operator_name", "Example Study")
    monkeypatch.setattr(settings, "operator_contact", "hello@example.org")
    monkeypatch.setattr(settings, "terms_url", "https://study.example.org/terms")
    _invite(owner_api, email="ana@example.org")
    text = " ".join(box.to("ana@example.org")[0][1].split())
    assert "You get this because Example Study entered your address to invite you." in text
    assert "at least 16" in text and "https://recallspring.org/privacy/" in text
    assert "write to hello@example.org" in text

    assert _post(_visitor(), "/auth/invitation-request", email="new@example.org").status_code == 202
    item = owner_api.get("/server/invitation-requests").json()["items"][0]
    _invite(owner_api, email="New@example.org", request_id=item["id"])
    assert "because this address asked for an invitation" in " ".join(box.to("New@example.org")[0][1].split())


def test_the_note_stays_only_while_the_account_it_made_is_here(owner_api: Api, frozen: FrozenClock) -> None:
    """Without a mail server too: the worker's round wipes the note of an invitation nobody can use any more."""
    withdrawn = _invite(owner_api, note="Withdrawn")
    assert owner_api.post(f"/server/invitations/{withdrawn['id']}/withdraw").json()["note"] is None
    _invite(owner_api, note="Expired")
    used = _invite(owner_api, note="Ana (biology group)")
    assert _join(_visitor(), used["code"], "ana").status_code == 201
    frozen.advance(days=8)
    assert "Expired" not in owner_api.get("/server/invitations").text
    mail.expire()
    with new_session() as db:
        assert list(db.scalars(select(Invitation.note).where(Invitation.note.isnot(None)))) == ["Ana (biology group)"]
        row = db.scalar(select(Invitation).where(Invitation.used_by.isnot(None)))
        assert row is not None
        row.used_by = None  # the account is gone
        db.commit()
    mail.expire()
    with new_session() as db:
        assert db.scalar(select(func.count(Invitation.id)).where(Invitation.note.isnot(None))) == 0


def test_withdrawing_stops_an_unsent_invitation_and_wipes_the_address(owner_api: Api, box: Box) -> None:
    box.fail = OSError("down")
    made = _invite(owner_api, email="ana@example.org")
    assert owner_api.get("/server/invitations").json()["items"][0]["mail"] == "waiting"
    assert owner_api.post(f"/server/invitations/{made['id']}/withdraw").json()["email"] is None
    with new_session() as db:
        assert db.scalar(select(func.count(MailMessage.id))) == 0
        assert db.scalar(select(Invitation.email)) is None


# ---------------------------------------------------------------- changing the address


def test_changing_needs_you_again_and_the_code(owner_api: Api, box: Box) -> None:
    _, api, _ = _learner("ana")
    assert api.post("/auth/email", {"email": "ana@example.org"}).json()["code"] == "confirm_required"
    api.post("/auth/confirm", {"password": PASSWORD})
    pending = api.post("/auth/email", {"email": "ana@example.org"}).json()["email"]
    assert pending["address"] is None and pending["pending"]["address"] == "ana@example.org"
    assert owner_api.post("/auth/email/confirm", {"code": box.code("ana@example.org")}).status_code == 403  # not theirs
    view = api.post("/auth/email/confirm", {"code": box.code("ana@example.org")}).json()["email"]
    assert view["address"] == "ana@example.org" and view["pending"] is None and view["required"] is True
    assert api.post("/auth/email", {"email": "ANA@example.org"}).json()["code"] == "email_same"
    assert _delete_address(api)["code"] == "email_required"
    items = api.get("/history").json()
    texts = [i["text"] for i in (items["items"] if isinstance(items, dict) else items)]
    assert "Email address confirmed" in texts


def test_the_old_address_can_undo_a_change(owner_api: Api, box: Box) -> None:
    c, api, user = _ana(box)
    _set_address(api, box, "thief@example.net")
    code, visitor = box.link("ana@example.org", "/from-email"), _visitor()
    view = _post(visitor, "/auth/mail-link", code=code).json()
    assert view == {"valid": True, "purpose": "undo", "username": "ana", "address": "ana@example.org"}
    assert _user("ana").email == "thief@example.net"  # opening it changes nothing
    # The other address was changed again meanwhile: its own undo must not win afterwards.
    _set_address(api, box, "thief2@example.net")
    theirs = box.link("thief@example.net", "/from-email")
    assert _post(visitor, "/auth/mail-link/use", code=code).json()["done"] is True
    assert _user("ana").email == "ana@example.org"
    assert c.get("/api/v1/auth/session").status_code == 401  # everyone is signed out
    assert _post(visitor, "/auth/mail-link/use", code=theirs).json()["code"] == "mail_link_invalid"
    assert _post(visitor, "/auth/mail-link/use", code=code).status_code == 403  # once
    assert "taken off" in box.to("thief2@example.net")[-1][0]


def test_undo_ends_after_seven_days(box: Box, frozen: FrozenClock) -> None:
    _, api, _ = _ana(box)
    _set_address(api, box, "new@example.org")
    code = box.link("ana@example.org", "/from-email")
    frozen.advance(days=7, minutes=1)
    assert _post(_visitor(), "/auth/mail-link", code=code).json()["valid"] is False


def test_undo_never_takes_an_address_from_another_account(box: Box) -> None:
    _, api, _ = _ana(box)
    _set_address(api, box, "new@example.org")
    code = box.link("ana@example.org", "/from-email")
    _, bor, _ = _learner("bor")
    bor.post("/auth/confirm", {"password": PASSWORD})
    _set_address(bor, box, "ana@example.org")
    r = _post(_visitor(), "/auth/mail-link/use", code=code)
    assert r.status_code == 409 and r.json()["code"] == "email_in_use"


def test_today_asks_an_older_account_for_an_address(box: Box) -> None:
    _, api, _ = _learner("ana")
    assert [i["kind"] for i in api.get("/dashboard").json()["attention"] if i["kind"] == "email"] == ["email"]
    api.post("/auth/confirm", {"password": PASSWORD})
    _set_address(api, box, "ana@example.org")
    assert not [i for i in api.get("/dashboard").json()["attention"] if i["kind"] == "email"]


# ---------------------------------------------------------------- notices


def test_the_learner_is_told_and_can_cancel_a_sign_in_link_from_the_message(
    owner_api: Api, box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(alerts, "send", lambda kind, **_: told.append(kind) or True)
    _, _, user = _ana(box)
    link = _sign_in_link(owner_api, user).json()["code"]
    body = box.to("ana@example.org")[-1][1]
    assert "in person" in body and link not in body  # told about it, never given it
    code, c = box.link("ana@example.org", "/from-email"), _visitor()
    assert _post(c, "/auth/mail-link", code=code).json()["purpose"] == "cancel_link"
    assert _post(c, "/auth/mail-link/use", code=code).json() == {
        "purpose": "cancel_link",
        "done": True,
        "cancelled": True,
    }
    assert told == ["sign_in_link", "sign_in_link_cancelled"]
    assert _post(c, "/auth/sign-in-link", code=link).json()["valid"] is False


def test_cancelling_too_late_says_so(owner_api: Api, box: Box) -> None:
    _, _, user = _ana(box)
    link = _sign_in_link(owner_api, user).json()["code"]
    code, c = box.link("ana@example.org", "/from-email"), _visitor()
    assert _post(c, "/auth/sign-in-link/use", code=link, new_password=NEW_PASSWORD).status_code == 200
    assert "set with a link" in box.to("ana@example.org")[-1][0]
    assert _post(c, "/auth/mail-link/use", code=code).json()["done"] is False


def test_account_changes_are_told_by_email(owner_api: Api, box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    _, api, user = _ana(box)
    api.post("/auth/password", {"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    owner_api.post(f"/server/accounts/{user.id}/suspend", SUSPEND)
    owner_api.post(f"/server/accounts/{user.id}/resume")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: PASSWORD)
    assert cli.reset_password("ana") == 0
    assert mail.deliver() == 1  # from the command line: the worker sends it
    subjects = [s for s, _ in box.to("ana@example.org")]
    assert subjects == [
        "Your RecallSpring password was changed",
        "Your RecallSpring account is suspended",
        "Your RecallSpring account works again",
        "Your RecallSpring password was reset",
    ]


def test_the_last_message_outlives_the_account(owner_api: Api, box: Box) -> None:
    _, _, user = _ana(box)
    box.fail = OSError("down")
    owner_api.post("/auth/confirm", {"password": PASSWORD})
    assert owner_api.post(f"/server/accounts/{user.id}/delete", {"username": "ana", "why": "asked"}).status_code == 204
    purge.run_due()
    with new_session() as db:
        assert db.get(User, user.id) is None
        assert db.scalar(select(func.count(MailCode.id))) == 0
        db.execute(text("UPDATE mail_messages SET next_try_at = created_at"))
        db.commit()
    box.fail = None
    assert mail.deliver() == 1
    assert "being deleted" in box.to("ana@example.org")[-1][0]
    with new_session() as db:
        assert db.scalar(text("SELECT count(*) FROM mail_messages WHERE to_email IS NOT NULL")) == 0


# ---------------------------------------------------------------- sending


def test_a_failed_message_is_tried_again_then_given_up(
    owner_api: Api, box: Box, frozen: FrozenClock, caplog: pytest.LogCaptureFixture
) -> None:
    box.fail = smtplib.SMTPServerDisconnected("ana@example.org is unknown")
    _invite(owner_api, email="ana@example.org")
    assert mail.deliver() == 0  # not due yet
    with new_session() as db:
        assert db.scalar(select(MailMessage.attempts)) == 1 and mail.trouble(db) is None
    for wait in mail.RETRY_AFTER:
        frozen.advance(seconds=wait.total_seconds())
        mail.deliver()
    with new_session() as db:
        row = db.scalar(select(MailMessage))
        assert row is not None and row.failed_at is not None and row.to_email is None and row.body is None
        assert mail.trouble(db) == "Email cannot be sent."
    assert "ana@example.org" not in caplog.text and "SMTPServerDisconnected" in caplog.text
    assert owner_api.get("/server/invitations").json()["items"][0]["mail"] == "failed"
    assert owner_api.get("/server").json()["mail"]["failed_today"] == 1


def test_an_address_that_does_not_exist_is_not_tried_again(owner_api: Api, box: Box) -> None:
    box.fail = smtplib.SMTPRecipientsRefused({"ana@example.org": (550, b"no such user")})
    _invite(owner_api, email="ana@example.org")
    with new_session() as db:
        assert db.scalar(select(MailMessage.failed_at)) is not None and mail.trouble(db) is None


def test_an_expired_code_is_never_sent_late(owner_api: Api, box: Box, frozen: FrozenClock) -> None:
    box.fail = OSError("down")
    _post(_visitor(), "/auth/join/email", code=_invite(owner_api)["code"], email="ana@example.org")
    box.fail = None
    frozen.advance(minutes=31)
    assert mail.deliver() == 0 and box.sent == []


def test_the_days_limit_refuses_codes_but_not_notices(
    owner_api: Api, box: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch, frozen: FrozenClock
) -> None:
    _, api, _ = _ana(box)
    monkeypatch.setattr(settings, "mail_daily_limit", 2)
    _invite(owner_api, email="b@example.org")
    r = owner_api.post("/server/invitations", {"email": "c@example.org"})
    assert r.status_code == 503 and r.json()["code"] == "mail_busy"
    assert len(owner_api.get("/server/invitations").json()["items"]) == 1  # no invitation without its message
    change = api.post("/auth/password", {"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert change.status_code == 200 and len(box.to("ana@example.org")) == 1
    with new_session() as db:
        assert "limit" in (mail.trouble(db) or "")
    frozen.advance(days=1, minutes=1)
    _invite(owner_api, email="c@example.org")


def test_old_rows_and_addresses_are_removed(owner_api: Api, box: Box, frozen: FrozenClock) -> None:
    _invite(owner_api, email="ana@example.org")
    frozen.advance(days=7, minutes=1)
    mail.expire()
    with new_session() as db:
        assert db.scalar(select(func.count(MailMessage.id))) == 0
        assert db.scalar(select(Invitation.email)) is None


def test_the_operator_hears_when_mail_does_not_go_out(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    posts: list[str] = []
    monkeypatch.setattr(alerts, "_post", lambda _url, message: posts.append(message) or True)
    monkeypatch.setattr(mail, "trouble", lambda _db: "Email cannot be sent.")
    on = {k: k == "mail" for k in alerts.KINDS}
    monkeypatch.setattr(alerts, "_config", lambda: {"url": "https://ntfy.example/x", "on": on})
    assert alerts.check_all() == {"mail": True}
    assert posts == ["Email cannot be sent. Open Settings › Server › Email."]


def test_the_operator_can_send_a_test(owner_api: Api, box: Box) -> None:
    assert owner_api.post("/server/mail/test").json()["code"] == "email_needed"
    owner_api.post("/auth/confirm", {"password": PASSWORD})
    _set_address(owner_api, box, "op@example.org")
    assert owner_api.post("/server/mail/test").json() == {"sent": True}
    assert box.sent[-1][1] == "Test from RecallSpring"
    for error, said in (
        (smtplib.SMTPAuthenticationError(535, b"bad secret-host"), "user name or password"),
        (smtplib.SMTPSenderRefused(553, b"x", "a@b.c"), "RS_MAIL_FROM"),
        (ssl.SSLCertVerificationError("x"), "certificate"),
        (ConnectionRefusedError("x"), "cannot be reached"),
    ):
        box.fail = error
        r = owner_api.post("/server/mail/test")
        assert r.status_code == 502 and said in r.json()["message"] and "secret-host" not in r.text
    _, learner, _ = _learner("ana")
    assert learner.post("/server/mail/test").status_code == 403


class FakeServer:
    made: list[FakeServer] = []

    def __init__(self, host: str, port: int, timeout: float, context: Any = None) -> None:
        self.calls: list[str] = [f"{type(self).__name__} {host}:{port}"]
        self.messages: list[EmailMessage] = []
        FakeServer.made.append(self)

    def starttls(self, context: ssl.SSLContext) -> None:
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login {user}")

    def send_message(self, message: EmailMessage) -> None:
        self.calls.append("send")
        self.messages.append(message)

    def quit(self) -> None:
        self.calls.append("quit")

    def close(self) -> None:
        self.calls.append("close")


class FakeTlsServer(FakeServer):
    pass


def test_the_connection_is_encrypted_before_signing_in(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeServer.made = []
    monkeypatch.setattr(smtplib, "SMTP", FakeServer)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeTlsServer)
    for name, value in {
        "smtp_host": "smtp.example.org",
        "smtp_username": "user",
        "smtp_password": SecretStr("not-a-real-one"),
        "mail_from": "account@mail.example.org",
        "operator_contact": "help@example.org",
    }.items():
        monkeypatch.setattr(settings, name, value)
    mail.send_now("ana@example.org", "Hello", "Text with š and a link\n")
    server = FakeServer.made[0]
    assert server.calls == ["FakeServer smtp.example.org:587", "starttls", "login user", "send", "quit"]
    m = server.messages[0]
    assert m["From"] == "RecallSpring <account@mail.example.org>" and m["To"] == "ana@example.org"
    assert m["Reply-To"] == "help@example.org" and m["Auto-Submitted"] == "auto-generated"
    assert m.get_content_type() == "text/plain" and "š" in m.get_content()
    monkeypatch.setattr(settings, "smtp_security", "tls")
    monkeypatch.setattr(settings, "smtp_port", 465)
    mail.send_now("ana@example.org", "Hello", "x")
    assert FakeServer.made[1].calls[:2] == ["FakeTlsServer smtp.example.org:465", "login user"]


def test_without_encryption_on_offer_nothing_is_sent(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    class Plain(FakeServer):
        def starttls(self, context: ssl.SSLContext) -> None:
            raise smtplib.SMTPNotSupportedError("no STARTTLS")

    FakeServer.made = []
    monkeypatch.setattr(smtplib, "SMTP", Plain)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.org")
    monkeypatch.setattr(settings, "mail_from", "account@mail.example.org")
    with pytest.raises(smtplib.SMTPNotSupportedError):
        mail.send_now("ana@example.org", "Hello", "x")
    assert FakeServer.made[0].calls == ["Plain smtp.example.org:587", "close"]


def test_settings_for_mail_are_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    base = get_settings().model_dump(include={"database_url"})
    with pytest.raises(ValueError, match="RS_SMTP_SECURITY"):
        Settings(**base, smtp_security="none", smtp_password=SecretStr("x"))
    with pytest.raises(ValueError, match="RS_MAIL_FROM"):
        Settings(**base, mail_from="RecallSpring <a@example.org>")
    s = Settings(**base, smtp_host="", smtp_username="", smtp_password="", mail_from="")  # type: ignore[arg-type]
    assert (s.smtp_host, s.smtp_username, s.smtp_password, s.mail_from) == (None, None, None, None)


@pytest.mark.parametrize(
    "bad", ["", "ana", "ana@example", "a b@example.org", "ana@example.org\r\nBcc: x@example.org", "čšž@example.org"]
)
def test_bad_addresses_are_refused(bad: str) -> None:
    with pytest.raises(Exception, match="valid email"):
        mail.check_address(bad)


def test_the_worker_does_not_send_what_the_api_is_sending(box: Box, frozen: FrozenClock) -> None:
    with new_session() as db:
        mail.enqueue(db, "test", "ana@example.org", "One", ["x"])
        db.commit()
    with new_session() as db:
        db.scalar(select(MailMessage).with_for_update())  # the API holds the row while it sends
        assert mail.deliver() == 0
    assert mail.deliver() == 1 and len(box.sent) == 1


def test_a_server_that_is_down_is_tried_once_a_round(box: Box, frozen: FrozenClock) -> None:
    tries: list[str] = []
    real = box.__call__

    def send(to: str, subject: str, body: str) -> None:
        tries.append(to)
        assert mail.deliver() == 0  # a second round in this process never waits for the first
        real(to, subject, body)

    with new_session() as db:
        for n in range(3):
            mail.enqueue(db, "test", f"a{n}@example.org", "One", ["x"])
        db.commit()
    box.fail = TimeoutError("hangs")
    mail.send_now, before = send, mail.send_now  # the box fixture puts the real one back
    try:
        assert mail.deliver() == 0 and len(tries) == 1
        box.fail = smtplib.SMTPRecipientsRefused({"x": (450, b"later")})
        assert mail.deliver() == 0 and len(tries) == 3  # about one address only: the others still get their turn
        box.fail = None
        frozen.advance(minutes=2)
        assert mail.deliver() == 3
    finally:
        mail.send_now = before


def test_only_hashes_of_codes_are_kept(box: Box) -> None:
    _, api, _ = _ana(box)
    _set_address(api, box, "new@example.org")
    with new_session() as db:
        rows = db.scalars(select(MailCode)).all()
        assert all(len(r.code_sha256) == 64 for r in rows)
        assert addresses.UNDO_DAYS == 7 and any(r.expires_at > clock.now() + timedelta(days=6) for r in rows)
