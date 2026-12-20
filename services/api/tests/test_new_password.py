"""Forgotten password by e-mail (ADR-016 §1, 2026-12-18): the same answer for everyone, a link that works once, and who
must not get into an account with a mailbox alone. No test talks to a mail server."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from recallspring_api.db import new_session
from recallspring_api.models import AccountNotice, AuditEvent, AuthSession, MailCode, MailMessage
from recallspring_api.services import mail, new_password

from .conftest import PASSWORD, SUSPEND, Api, FrozenClock
from .softkey import SoftKey
from .test_invitations import NEW_PASSWORD, _learner, _sign_in_link
from .test_mail import Box, _ana, _post, _set_address, _user, _visitor, box  # noqa: F401 - box is a fixture
from .test_passkeys import LOCAL, _add
from .test_passkeys import _post as _post_from

ANA = "ana@example.org"
SUBJECT = "Choose a new RecallSpring password"
OTHER = "another long passphrase"


@pytest.fixture(autouse=True)
def _operator(owner_api: Api) -> None:
    """The first account runs the server and gets no links, so the learners here are never the first."""


def _forgot(address: str, c: TestClient | None = None) -> Any:
    return _post(c or _visitor(), "/auth/forgot-password", email=address)


def _link(box: Box, address: str = ANA) -> str:  # noqa: F811
    assert _forgot(address).status_code == 202
    assert box.to(address)[-1][0] == SUBJECT, box.to(address)
    return box.link(address, "/new-password")


def _use(code: str, password: str = NEW_PASSWORD, c: TestClient | None = None) -> Any:
    return _post(c or _visitor(), "/auth/new-password/use", code=code, new_password=password)


def _login(name: str, password: str) -> int:
    return _post(_visitor(), "/auth/login", username=name, password=password).status_code


def _notices(api: Api) -> list[str]:
    return [n["state"] for n in api.get("/auth/passkeys").json()["notices"]]


# ---------------------------------------------------------------- the way back in


def test_a_forgotten_password_is_replaced_once(box: Box) -> None:  # noqa: F811
    old, _, user = _ana(box)
    code = _link(box, "ANA@example.org".lower())
    body = box.to(ANA)[-1][1]
    assert "account ana" in body and "once, for 1 hour" in body
    c = _visitor()
    assert _post(c, "/auth/new-password", code=code).json() == {"valid": True, "username": "ana", "second_step": None}
    assert old.get("/api/v1/auth/session").status_code == 200  # opening the link changes nothing
    r = _use(code, c=c)
    assert r.status_code == 200 and r.json()["user"]["username"] == "ana"
    assert old.get("/api/v1/auth/session").status_code == 401  # everyone else is signed out
    assert _login("ana", PASSWORD) == 401 and _login("ana", NEW_PASSWORD) == 200
    assert "with the link sent to this address" in box.to(ANA)[-1][1]
    api = Api(c)
    view = api.get("/auth/passkeys").json()
    assert view["confirmed_until"]  # so a passkey they do not know can be removed at once
    assert _notices(api) == ["emailed"]
    assert "account" in [i["kind"] for i in api.get("/dashboard").json()["attention"]]
    again = _use(code, OTHER)
    assert again.status_code == 403 and again.json()["code"] == "password_link_invalid"
    assert _post(_visitor(), "/auth/new-password", code=code).json() == {
        "valid": False,
        "username": None,
        "second_step": None,
    }
    with new_session() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "auth.password_reset_by_email"))
        assert event is not None and event.target_id == user.id and event.details["signed_out"] >= 1
        assert "example.org" not in str([e.details for e in db.scalars(select(AuditEvent))])


def test_the_address_is_found_whatever_its_capitals(box: Box) -> None:  # noqa: F811
    _ana(box)
    assert _forgot("  ANA@Example.org ").status_code == 202
    assert box.to(ANA)[-1][0] == SUBJECT  # sent to the address as confirmed, not as typed


def test_the_link_ends_after_an_hour_and_a_new_one_replaces_it(box: Box, frozen: FrozenClock) -> None:  # noqa: F811
    _ana(box)
    first = _link(box)
    second = _link(box)
    assert first != second and _use(first).status_code == 403
    frozen.advance(minutes=61)
    assert _use(second).status_code == 403
    assert _use("x" * 32).status_code == 403
    assert _login("ana", PASSWORD) == 200


def test_two_uses_at_once_set_one_password(box: Box) -> None:  # noqa: F811
    _, _, ana = _ana(box)
    code = _link(box)
    visitors = [_visitor(), _visitor()]
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda i: _use(code, [NEW_PASSWORD, OTHER][i], visitors[i]).status_code, (0, 1)))
    assert sorted(answers) == [200, 403]
    with new_session() as db:
        mine = (AuthSession.user_id == ana.id, AuthSession.revoked_at.is_(None))
        open_sessions = db.scalar(select(func.count(AuthSession.id)).where(*mine))
        assert open_sessions == 1


def test_a_change_in_settings_at_the_same_moment_is_never_a_server_error(box: Box) -> None:  # noqa: F811
    _, api, _ = _ana(box)
    code, visitor = _link(box), _visitor()
    mine = {"current_password": PASSWORD, "new_password": OTHER}
    with ThreadPoolExecutor(2) as pool:
        changed = pool.submit(lambda: api.post("/auth/password", mine).status_code)
        used = pool.submit(lambda: _use(code, NEW_PASSWORD, visitor).status_code)
    assert used.result() in (200, 403) and changed.result() in (200, 401)
    assert 200 in (used.result(), changed.result())
    assert sorted((_login("ana", NEW_PASSWORD), _login("ana", OTHER))) == [200, 401]


def test_only_a_hash_of_the_code_is_kept(box: Box) -> None:  # noqa: F811
    _ana(box)
    code = _link(box)
    with new_session() as db:
        rows = list(db.scalars(select(MailCode).where(MailCode.purpose == "new_password")))
        assert len(rows) == 1 and code not in rows[0].code_sha256
        assert all(m.body is None and m.to_email is None for m in db.scalars(select(MailMessage)))


# ---------------------------------------------------------------- nothing is given away


def test_the_answer_is_the_same_for_every_address(owner_api: Api, box: Box) -> None:  # noqa: F811
    _, _, user = _ana(box)
    _, bor, _ = _learner("bor")
    bor.post("/auth/confirm", {"password": PASSWORD})
    _set_address(bor, box, "bor@example.org")
    owner_api.post("/auth/confirm", {"password": PASSWORD})
    _set_address(owner_api, box, "op@example.org")
    owner_api.post(f"/server/accounts/{user.id}/suspend", SUSPEND)
    box.sent.clear()
    answers = [_forgot(a) for a in ("nobody@example.org", "bor@example.org", ANA, "op@example.org")]
    assert len({(r.status_code, r.text, r.headers.get("cache-control")) for r in answers}) == 1
    assert box.to("nobody@example.org") == []  # nobody can write to strangers through this server
    assert box.to("bor@example.org")[0][0] == SUBJECT


def test_the_work_is_done_after_the_answer(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Whatever goes wrong with the message, the page never shows it, and no log names the address."""

    def broken(*_: Any) -> None:
        raise RuntimeError(f"no such address {ANA}")

    _ana(box)
    monkeypatch.setattr(new_password, "_send_link", broken)
    seen: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: seen.append(record.getMessage())  # type: ignore[method-assign]
    logging.getLogger("recallspring_api").addHandler(handler)
    try:
        assert _forgot(ANA).json() == {"accepted": True}
    finally:
        logging.getLogger("recallspring_api").removeHandler(handler)
    assert any("RuntimeError" in m for m in seen) and not any("example.org" in m for m in seen)


def test_requests_are_limited_per_address_and_per_visitor(box: Box, frozen: FrozenClock) -> None:  # noqa: F811
    _ana(box)
    for _ in range(5):
        assert _forgot(ANA).status_code == 202  # each from a fresh visitor: the page never says it was too many
    assert len(box.to(ANA)) == 3
    assert _use(box.link(ANA, "/new-password")).status_code == 200  # the last one sent still works
    c = _visitor()
    codes = [_forgot("nobody@example.org", c).status_code for _ in range(6)]
    assert codes == [202] * 5 + [429]
    box.sent.clear()
    for _ in range(8):
        frozen.advance(hours=1, minutes=1)
        _forgot(ANA)
    assert len(box.to(ANA)) == 3  # six a day in all


def test_they_never_use_up_the_days_messages(
    box: Box,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, api, _ = _ana(box)
    monkeypatch.setattr(mail.get_settings(), "mail_daily_limit", 6)
    with new_session() as db:
        assert mail.share() == 2 and mail.trouble(db) is None
    for _ in range(3):
        _forgot(ANA)
    assert len(box.to(ANA)) == 2
    with new_session() as db:
        assert "forgotten passwords" in str(mail.trouble(db))
    assert api.post("/auth/email", {"email": "new@example.org"}).status_code == 200  # a code still goes out
    assert "Your code is" in box.to("new@example.org")[-1][1]


def test_only_our_own_page_and_only_with_email(owner_api: Api, box: Box, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c = _visitor()
    assert c.get("/api/v1/auth/setup").json()["password_by_email"] is True
    away = {"Origin": "https://elsewhere.example", "Sec-Fetch-Site": "cross-site"}
    for path, body in (
        ("/auth/forgot-password", {"email": ANA}),
        ("/auth/new-password/use", {"code": "x" * 32, "new_password": NEW_PASSWORD}),
    ):
        r = c.post(f"/api/v1{path}", json=body, headers=away)
        assert r.status_code == 403 and r.json()["code"] == "cross_site"
    assert _forgot("not an address").status_code == 422
    monkeypatch.setattr(mail.get_settings(), "smtp_host", None)
    monkeypatch.setattr(mail.get_settings(), "mail_from", None)
    assert c.get("/api/v1/auth/setup").json()["password_by_email"] is False
    assert _forgot(ANA).json()["code"] == "mail_not_set"


# ---------------------------------------------------------------- who must not get in


def test_a_broken_into_old_mailbox_puts_the_address_back_but_never_gets_in(
    box: Box,  # noqa: F811
    frozen: FrozenClock,
) -> None:
    """The learner changed the address because somebody reads the old mailbox."""
    _, api, _ = _ana(box)
    _set_address(api, box, "new@example.org")
    undo = box.link(ANA, "/from-email")
    assert _post(_visitor(), "/auth/mail-link/use", code=undo).json()["done"] is True
    assert "They cannot sign in with it" in box.to("new@example.org")[-1][1]
    for days in (0, 30, 200):  # waiting does not help
        frozen.advance(days=days)
        _forgot(ANA)
        subject, body = box.to(ANA)[-1]
        assert "cannot be changed by email" in subject and "/new-password#" not in body
    assert _login("ana", PASSWORD) == 200  # the learner still gets in with the password
    c = _visitor()
    mine = Api(c)
    mine.login("ana")
    assert _notices(mine) == ["put_back"] and mine.get("/auth/passkeys").json()["email"]["put_back"] is True
    assert mine.post("/auth/email/keep").json()["code"] == "confirm_required"  # a borrowed browser cannot say so
    mine.post("/auth/confirm", {"password": PASSWORD})
    assert _set_address(mine, box, "new@example.org")["put_back"] is False
    assert _notices(mine) == []
    assert _link(box, "new@example.org")
    box.sent.clear()
    _forgot(ANA)
    assert box.sent == []  # the old address belongs to no account any more


def test_the_learner_gets_the_account_back_from_a_thief_who_changed_the_address(box: Box) -> None:  # noqa: F811
    _, thief, _ = _ana(box)
    _set_address(thief, box, "thief@example.net")
    theirs = _link(box, "thief@example.net")
    undo = box.link(ANA, "/from-email")
    assert _post(_visitor(), "/auth/mail-link/use", code=undo).json()["done"] is True
    assert _use(theirs, OTHER).status_code == 403  # the link sent to the thief's address ends with it
    c = _visitor()
    mine = Api(c)
    mine.login("ana")
    mine.post("/auth/confirm", {"password": PASSWORD})
    kept = mine.post("/auth/email/keep").json()
    assert kept["email"]["put_back"] is False and kept["notices"] == []
    assert _use(_link(box)).status_code == 200
    with new_session() as db:
        actions = list(db.scalars(select(AuditEvent.action)))
    assert "auth.email_undone" in actions and "auth.email_kept" in actions


def test_a_link_ends_when_the_address_or_the_password_changes(box: Box) -> None:  # noqa: F811
    _, api, _ = _ana(box)
    code = _link(box)
    _set_address(api, box, "new@example.org")
    assert _use(code).status_code == 403
    code = _link(box, "new@example.org")
    assert api.post("/auth/password", {"current_password": PASSWORD, "new_password": NEW_PASSWORD}).status_code == 200
    assert _use(code, OTHER).status_code == 403


def test_a_new_password_ends_the_operators_link_and_the_other_way_round(owner_api: Api, box: Box) -> None:  # noqa: F811
    _, _, user = _ana(box)
    mine = _link(box)
    theirs = _sign_in_link(owner_api, user).json()["code"]
    assert _post(_visitor(), "/auth/sign-in-link/use", code=theirs, new_password=OTHER).status_code == 200
    assert _use(mine).status_code == 403
    theirs = _sign_in_link(owner_api, user).json()["code"]
    assert _use(_link(box)).status_code == 200
    assert _post(_visitor(), "/auth/sign-in-link/use", code=theirs, new_password=OTHER).status_code == 403
    assert _login("ana", NEW_PASSWORD) == 200


def test_the_operator_and_a_closed_account_are_told_why_not(owner_api: Api, box: Box) -> None:  # noqa: F811
    owner_api.post("/auth/confirm", {"password": PASSWORD})
    _set_address(owner_api, box, "op@example.org")
    _forgot("op@example.org")
    body = box.to("op@example.org")[-1][1]
    assert "reset-password --username" in body and "/new-password#" not in body
    _, _, user = _ana(box)
    code = _link(box)
    owner_api.post(f"/server/accounts/{user.id}/suspend", {**SUSPEND, "closed": True})
    assert _use(code).status_code == 403
    _forgot(ANA)
    subject, body = box.to(ANA)[-1]
    assert "suspended" in subject and "/new-password#" not in body
    assert _login("ana", PASSWORD) != 200


def test_undo_still_works_after_a_new_password_by_email(box: Box) -> None:  # noqa: F811
    """A thief with the password moves the address and sets another password: the old address can still be put back."""
    _, api, _ = _ana(box)
    _set_address(api, box, "thief@example.net")
    undo = box.link(ANA, "/from-email")
    assert _use(_link(box, "thief@example.net"), OTHER).status_code == 200
    assert _post(_visitor(), "/auth/mail-link/use", code=undo).json()["done"] is True
    assert _user("ana").email == ANA


# ---------------------------------------------------------------- a new password with a passkey


def test_a_passkey_stands_in_for_a_forgotten_password(owner_api: Api) -> None:
    _post_from(owner_api, "/auth/confirm", {"password": PASSWORD})
    key = SoftKey()
    _add(owner_api, key)

    def proof() -> dict[str, Any]:
        opts = _post_from(owner_api, "/auth/confirm/passkey/options").json()
        return {"challenge_id": opts["challenge_id"], "credential": key.get(opts["options"], LOCAL)}

    both = {"passkey": proof(), "current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert _post_from(owner_api, "/auth/password", both).status_code == 422
    assert _post_from(owner_api, "/auth/password", {"new_password": NEW_PASSWORD}).status_code == 422  # no proof
    used = proof()
    assert _post_from(owner_api, "/auth/password", {"passkey": used, "new_password": NEW_PASSWORD}).status_code == 200
    again = _post_from(owner_api, "/auth/password", {"passkey": used, "new_password": OTHER})
    assert again.status_code in (400, 401)  # one touch, one change
    assert owner_api.client.get("/api/v1/auth/session").status_code == 200  # this browser stays signed in
    with new_session() as db:
        assert db.scalar(select(func.count(AccountNotice.id))) == 0


def test_another_accounts_passkey_changes_nothing(owner_api: Api) -> None:
    _post_from(owner_api, "/auth/confirm", {"password": PASSWORD})
    _add(owner_api, SoftKey())
    _, bor, _ = _learner("bor")
    _post_from(bor, "/auth/confirm", {"password": PASSWORD})
    theirs = SoftKey()
    _add(bor, theirs)
    opts = _post_from(owner_api, "/auth/confirm/passkey/options").json()
    wrong = {"challenge_id": opts["challenge_id"], "credential": theirs.get(opts["options"], LOCAL)}
    assert _post_from(owner_api, "/auth/password", {"passkey": wrong, "new_password": NEW_PASSWORD}).status_code == 401
