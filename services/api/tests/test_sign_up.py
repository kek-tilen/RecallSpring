"""Open sign-up and the terms of use (ADR-016 §1, 2026-12-19): closed by default, opened only when everything works,
two limits, pauses that end by themselves, and an answer that never says whether an address has an account."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from recallspring_api import backup
from recallspring_api.config import Settings
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, Course, MailCode, MailMessage, OpenSignUp, SignUp, User
from recallspring_api.services import accounts, alerts, mail, sign_up

from .conftest import PASSWORD, Api, FrozenClock, make_user
from .test_alerts import TOPIC, Phone, _set, phone  # noqa: F401 - a fixture
from .test_invitations import NEW_PASSWORD
from .test_mail import Box, _invite, _post, _visitor, box  # noqa: F401 - a fixture

TERMS = "https://example.org/terms/"


@pytest.fixture
def ready(box: Box, settings: Settings, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch) -> Box:  # noqa: F811
    """A server on which everything open sign-up needs works."""
    for name, value in {
        "open_sign_up": True,
        "operator_name": "Example Operator",
        "operator_contact": "help@example.org",
        "terms_url": TERMS,
        "terms_version": 1,
        "max_accounts": 50,
        "backup_enabled": True,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(accounts, "learners_disk", lambda: accounts.Disk(used=10, total=100))
    _backup(monkeypatch, frozen)
    return box


def _backup(monkeypatch: pytest.MonkeyPatch, frozen: FrozenClock, **status: Any) -> None:
    status = {"last_success_at": frozen().isoformat(), **status}
    monkeypatch.setattr(backup, "read_status", lambda: status)
    monkeypatch.setattr(backup, "folder_missing", lambda: False)


def _open(api: Api, total: int = 20, daily: int = 5, confirm: bool = True) -> Any:
    if confirm:
        assert api.post("/auth/confirm", {"password": PASSWORD}).status_code == 200
    return api.post("/server/sign-up/open", {"total": total, "daily": daily})


def _state(api: Api) -> tuple[str, str | None]:
    view = api.get("/server/sign-up").json()
    return view["state"], view["reason"]


def _ask(c: TestClient, email: str, token: str | None = None) -> Any:
    return _post(c, "/auth/sign-up/email", email=email, token=token)


def _finish(c: TestClient, token: str, code: str, name: str, **more: Any) -> Any:
    body = {"token": token, "email_code": code, "username": name, "password": NEW_PASSWORD, "timezone": "UTC"}
    return _post(c, "/auth/sign-up", **{**body, "adult": True, "terms_version": 1, **more})


def _sign_up(box: Box, name: str, **more: Any) -> Any:  # noqa: F811
    c, email = _visitor(), f"{name}@example.org"
    asked = _ask(c, email)
    assert asked.status_code == 202, asked.text
    return _finish(c, asked.json()["token"], box.code(email), name, **more)


# ---------------------------------------------------------------- closed unless two locks are open


def test_it_is_closed_by_default(owner_api: Api, box: Box) -> None:  # noqa: F811
    assert owner_api.get("/auth/setup").json()["sign_up"] is False
    view = owner_api.get("/server/sign-up").json()
    assert (view["allowed"], view["state"], view["checks"]) == (False, "closed", [])
    refused = _ask(_visitor(), "ana@example.org")
    assert refused.status_code == 403 and refused.json()["code"] == "sign_up_closed"
    opened = _open(owner_api)
    assert opened.status_code == 403 and opened.json()["code"] == "sign_up_not_allowed"
    assert box.sent == []


def test_only_a_cloud_server_can_allow_it(
    owner_api: Api, ready: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "deployment", "self_hosted")
    assert _open(owner_api).json()["code"] == "sign_up_not_allowed"


def test_the_operator_opens_it_after_confirming_and_closes_it_at_once(owner_api: Api, ready: Box) -> None:
    refused = _open(owner_api, confirm=False)
    assert refused.status_code == 403 and _state(owner_api) == ("closed", None)
    opened = _open(owner_api, total=20, daily=5).json()
    assert (opened["state"], opened["total"], opened["daily"], opened["places_left"]) == ("open", 20, 5, 19)
    assert _visitor().get("/api/v1/auth/setup").json()["sign_up"] is True
    assert _open(owner_api, total=30, daily=5).json()["total"] == 30
    asked = _ask(c := _visitor(), "ana@example.org").json()["token"]
    assert owner_api.post("/server/sign-up/close").json()["state"] == "closed"
    late = _finish(c, asked, ready.code("ana@example.org"), "ana")  # also for someone in the middle of it
    assert late.status_code == 403 and late.json()["code"] == "sign_up_closed"
    with new_session() as db:
        actions = list(db.scalars(select(AuditEvent.action).where(AuditEvent.action.startswith("sign_up."))))
    assert sorted(actions) == ["sign_up.changed", "sign_up.closed", "sign_up.opened"]


def test_a_learner_cannot_see_or_open_it(owner_api: Api, ready: Box) -> None:
    make_user("marko")
    learner = Api(TestClient(create_app()))
    assert learner.login("marko").status_code == 200
    assert learner.get("/server/sign-up").status_code == 403
    assert _open(learner).status_code == 403
    assert learner.post("/server/sign-up/close").status_code == 403


@pytest.mark.parametrize(
    ("missing", "setting", "value"),
    [
        ("mail", "smtp_host", None),
        ("operator", "operator_contact", None),
        ("terms", "terms_url", None),
        ("max_accounts", "max_accounts", None),
        ("backup", "backup_enabled", False),
    ],
)
def test_each_missing_thing_keeps_it_closed_and_pauses_it(
    owner_api: Api,
    ready: Box,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
    setting: str,
    value: Any,
) -> None:
    right = getattr(settings, setting)
    monkeypatch.setattr(settings, setting, value)
    refused = _open(owner_api)
    assert refused.status_code == 409 and refused.json()["details"]["missing"] == [missing]
    monkeypatch.setattr(settings, setting, right)
    assert _open(owner_api).json()["state"] == "open"
    monkeypatch.setattr(settings, setting, value)
    assert _state(owner_api)[0] == "paused"
    assert _ask(_visitor(), "ana@example.org").json()["code"] == "sign_up_closed"


def test_a_failed_backup_or_a_full_disk_keeps_it_closed(
    owner_api: Api, ready: Box, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _backup(monkeypatch, frozen, last_error={"at": frozen().isoformat(), "message": "x"})
    assert _open(owner_api).json()["details"]["missing"] == ["backup"]
    _backup(monkeypatch, frozen)
    monkeypatch.setattr(accounts, "learners_disk", lambda: accounts.Disk(used=70, total=100))
    assert _open(owner_api).json()["details"]["missing"] == ["disk"]


def test_more_places_than_the_server_takes_are_refused(owner_api: Api, ready: Box) -> None:
    refused = _open(owner_api, total=51)
    assert refused.status_code == 422 and refused.json()["code"] == "sign_up_limit"


def test_taking_the_setting_away_closes_it_for_good(
    owner_api: Api, ready: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(owner_api)
    monkeypatch.setattr(settings, "open_sign_up", False)
    assert _visitor().get("/api/v1/auth/setup").json()["sign_up"] is False
    sign_up.expire()
    monkeypatch.setattr(settings, "open_sign_up", True)
    assert _state(owner_api) == ("closed", None)


# ---------------------------------------------------------------- the way in


def test_signing_up_makes_an_account_with_a_confirmed_address(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    made = _sign_up(ready, "ana")
    assert made.status_code == 201, made.text
    assert made.json()["user"]["operator"] is False and made.json()["user"]["onboarded_at"] is None
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == "ana"))
        assert user is not None and user.email == "ana@example.org" and user.email_confirmed_at is not None
        assert (user.joined_by, user.terms_version, user.role) == ("sign_up", 1, "learner")
        assert user.terms_accepted_at is not None
        details = [str(d) for d in db.scalars(select(AuditEvent.details))]
    assert not any("example.org" in d for d in details)
    view = owner_api.get("/server/sign-up").json()
    assert (view["day"], view["week"], view["places_left"]) == (1, 1, 18)
    ana = next(a for a in owner_api.get("/server/accounts").json()["items"] if a["username"] == "ana")
    assert ana["joined_by"] == "sign_up" and ana["invited"] is False and "email" not in ana


def test_a_started_sign_up_works_once_and_only_with_its_own_token(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    c = _visitor()
    token = _ask(c, "ana@example.org").json()["token"]
    code = ready.code("ana@example.org")
    other = _finish(c, "x" * 32, code, "ana")
    assert other.status_code == 403 and other.json()["code"] == "sign_up_expired"
    assert _finish(c, token, "000000" if code != "000000" else "111111", "ana").json()["code"] == "mail_code_wrong"
    assert _finish(c, token, code, "owner").json()["code"] == "username_taken"  # the code is still good
    assert _finish(c, token, code, "ana").status_code == 201
    assert _finish(_visitor(), token, code, "ana2").json()["code"] == "sign_up_expired"


def test_taken_names_cannot_be_tried_without_end(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    c = _visitor()
    token = _ask(c, "ana@example.org").json()["token"]
    code = ready.code("ana@example.org")
    for _ in range(20):
        assert _finish(c, token, code, "owner").json()["code"] == "username_taken"
    stopped = _finish(c, token, code, "ana")
    assert stopped.status_code == 429 and stopped.json()["code"] == "too_many_attempts"


def test_another_code_keeps_the_same_sign_up(owner_api: Api, ready: Box, frozen: FrozenClock) -> None:
    _open(owner_api)
    c = _visitor()
    token = _ask(c, "ana@example.org").json()["token"]
    assert _ask(c, "ana.b@example.org", token).json()["token"] == token
    assert _finish(c, token, ready.code("ana.b@example.org"), "ana").status_code == 201
    late = _ask(c, "late@example.org").json()["token"]
    frozen.advance(minutes=31)
    assert _finish(c, late, ready.code("late@example.org"), "late").json()["code"] == "mail_code_expired"
    frozen.advance(hours=2)
    assert _finish(c, late, ready.code("late@example.org"), "late").json()["code"] == "sign_up_expired"


def test_the_answer_never_says_that_an_address_has_an_account(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    assert _sign_up(ready, "ana").status_code == 201
    taken, free = _ask(_visitor(), "ANA@example.org"), _ask(_visitor(), "new@example.org")
    assert (taken.status_code, set(taken.json())) == (free.status_code, set(free.json())) == (202, {"token"})
    assert len(taken.json()["token"]) == len(free.json()["token"])
    subject, body = ready.to("ANA@example.org")[-1]
    assert "already has a RecallSpring account" in subject and "Your code" not in body


def test_only_our_own_page_and_a_real_address(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    c = _visitor()
    assert _ask(c, "not an address").status_code == 422
    for path, body in (
        ("email", {"email": "a@example.org"}),
        ("", {"token": "x", "email_code": "123456", "username": "ana", "password": NEW_PASSWORD, "timezone": "UTC"}),
    ):
        url = f"/api/v1/auth/sign-up/{path}".rstrip("/")
        assert c.post(url, json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert ready.sent == []


def test_codes_are_limited_per_address_and_per_visitor(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    for _ in range(3):
        assert _ask(_visitor(), "ana@example.org").status_code == 202
    again = _ask(_visitor(), "Ana@example.org")
    assert again.status_code == 429 and again.json()["code"] == "too_many_codes"
    c = _visitor()
    for n in range(5):
        assert _ask(c, f"a{n}@example.org").status_code == 202
    assert _ask(c, "a9@example.org").json()["code"] == "too_many_attempts"


# ---------------------------------------------------------------- limits and pauses


def test_open_invitations_keep_their_places(owner_api: Api, ready: Box) -> None:
    _open(owner_api, total=3)
    promised = _invite(owner_api, email="promised@example.org")
    assert promised["email"] == "promised@example.org"
    assert _sign_up(ready, "ana").status_code == 201  # owner, promised, ana
    assert _state(owner_api) == ("paused", "accounts_full")
    assert _ask(_visitor(), "late@example.org").json()["code"] == "sign_up_closed"
    code = ready.link("promised@example.org", "/join")
    body = {"code": code, "username": "promised", "password": NEW_PASSWORD, "timezone": "UTC"}
    joined = _post(_visitor(), "/auth/join", **body, adult=True, terms_version=1)
    assert joined.status_code == 201, joined.text


def test_the_last_place_goes_to_one(owner_api: Api, ready: Box) -> None:
    _open(owner_api, total=2)
    started = []
    for name in ("ana", "bor", "cene"):
        c = _visitor()
        started.append((c, name, _ask(c, f"{name}@example.org").json()["token"], ready.code(f"{name}@example.org")))
    answers: list[int] = []
    together = threading.Barrier(len(started))

    def finish(c: TestClient, name: str, token: str, code: str) -> None:
        together.wait()
        answers.append(_finish(c, token, code, name).status_code)

    threads = [threading.Thread(target=finish, args=one) for one in started]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(answers) == [201, 403, 403]
    with new_session() as db:
        assert db.scalar(select(func.count(User.id))) == 2


def test_the_daily_limit_looks_24_hours_back(
    owner_api: Api, ready: Box, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(owner_api, daily=2)
    assert _sign_up(ready, "ana").status_code == 201
    frozen.advance(hours=8)  # past midnight: no second lot at 00:01
    assert _sign_up(ready, "bor").status_code == 201
    assert _state(owner_api) == ("paused", "daily_limit")
    frozen.advance(hours=15, minutes=59)
    sign_up.expire()
    assert _state(owner_api) == ("paused", "daily_limit")
    frozen.advance(minutes=2)
    _backup(monkeypatch, frozen)
    assert _state(owner_api) == ("open", None)


def test_a_deleted_account_does_not_give_the_day_its_place_back(owner_api: Api, ready: Box) -> None:
    _open(owner_api, daily=1)
    assert _sign_up(ready, "ana").status_code == 201
    with new_session() as db:
        db.execute(update(User).where(User.username == "ana").values(deleted_at=func.now()))
        db.commit()
    assert _state(owner_api) == ("paused", "daily_limit")


def test_it_pauses_and_goes_on_by_itself(
    owner_api: Api, ready: Box, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(owner_api)
    monkeypatch.setattr(accounts, "learners_disk", lambda: accounts.Disk(used=71, total=100))
    assert _state(owner_api) == ("paused", "disk")
    assert _visitor().get("/api/v1/auth/setup").json()["sign_up"] is False
    monkeypatch.setattr(accounts, "learners_disk", lambda: accounts.Disk(used=10, total=100))
    assert _state(owner_api) == ("open", None)
    frozen.advance(days=3)
    assert _state(owner_api) == ("paused", "backup")
    _backup(monkeypatch, frozen)
    assert _state(owner_api) == ("open", None)
    owner_api.login("owner")
    owner_api.post("/server/sign-up/close")
    assert _state(owner_api) == ("closed", None)  # what the operator closed stays closed


def test_mail_that_does_not_go_out_pauses_it(owner_api: Api, ready: Box, frozen: FrozenClock) -> None:
    _open(owner_api)
    c = _visitor()
    ready.fail = OSError("down")
    assert _ask(c, "ana@example.org").status_code == 202
    for minutes in (1, 5):
        frozen.advance(minutes=minutes)
        mail.deliver()
    assert _state(owner_api) == ("paused", "mail")
    ready.fail = None
    frozen.advance(minutes=15)
    mail.deliver()
    assert _state(owner_api) == ("open", None)


def test_sign_up_codes_have_a_share_and_leave_passwords_theirs(
    owner_api: Api, ready: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _open(owner_api)
    assert _sign_up(ready, "ana").status_code == 201
    monkeypatch.setattr(settings, "mail_daily_limit", 9)
    for n in range(2):
        assert _ask(_visitor(), f"a{n}@example.org").status_code == 202
    assert _state(owner_api) == ("paused", "mail_share")
    assert _post(_visitor(), "/auth/forgot-password", email="ana@example.org").status_code == 202
    assert "/new-password#" in ready.to("ana@example.org")[-1][1]
    with new_session() as db:
        assert mail.trouble(db) is None


def test_one_address_that_takes_no_mail_is_not_a_broken_server(owner_api: Api, ready: Box, frozen: FrozenClock) -> None:
    with new_session() as db:
        for sent, attempts in ((None, 4), (frozen(), 0)):
            db.add(
                MailMessage(
                    id=uuid.uuid4(),
                    kind="code",
                    subject="x",
                    attempts=attempts,
                    sent_at=sent,
                    created_at=frozen() - timedelta(minutes=10),
                    next_try_at=frozen() + timedelta(hours=1),
                )
            )
        db.commit()
        assert mail.stuck(db) is False


def test_the_phone_hears_of_a_pause_once(
    owner_api: Api,
    ready: Box,
    phone: Phone,  # noqa: F811
    frozen: FrozenClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set(owner_api, url=TOPIC)
    _open(owner_api, daily=1)
    assert "sign_up" not in alerts.check_all()
    assert _sign_up(ready, "ana").status_code == 201
    phone.status = 503
    assert alerts.check_all()["sign_up"] is False
    phone.status = 200
    assert alerts.check_all()["sign_up"] is True
    assert "number of new accounts" in phone[-1]["body"] and "ana" not in phone[-1]["body"]
    frozen.advance(hours=5)
    assert "sign_up" not in alerts.check_all()
    frozen.advance(hours=20)
    _backup(monkeypatch, frozen)
    assert "sign_up" not in alerts.check_all()  # it goes on
    assert _sign_up(ready, "bor").status_code == 201
    assert alerts.check_all()["sign_up"] is True


def test_started_sign_ups_go_after_a_day(owner_api: Api, ready: Box, frozen: FrozenClock) -> None:
    _open(owner_api)
    assert _ask(_visitor(), "ana@example.org").status_code == 202
    frozen.advance(hours=25)
    mail.expire()
    with new_session() as db:
        assert db.scalar(select(func.count(MailCode.id))) == 0  # the address is gone
    frozen.advance(hours=2)
    sign_up.expire()
    with new_session() as db:
        assert db.scalar(select(func.count(SignUp.id))) == 0
        assert db.scalar(select(func.count(OpenSignUp.id))) == 1


# ---------------------------------------------------------------- the terms of use


def test_signing_up_and_joining_need_both_boxes(owner_api: Api, ready: Box) -> None:
    _open(owner_api)
    c = _visitor()
    token = _ask(c, "ana@example.org").json()["token"]
    code = ready.code("ana@example.org")
    assert _finish(c, token, code, "ana", adult=False).json()["code"] == "terms_needed"
    assert _finish(c, token, code, "ana", terms_version=None).json()["code"] == "terms_needed"
    assert _finish(c, token, code, "ana", terms_version=2).json()["code"] == "terms_changed"
    assert _visitor().get("/api/v1/auth/operator").json()["terms"] == {"url": TERMS, "version": 1, "min_age": 16}
    _invite(owner_api, email="bor@example.org")
    body = {
        "code": ready.link("bor@example.org", "/join"),
        "username": "bor",
        "password": NEW_PASSWORD,
        "timezone": "UTC",
    }
    assert _post(c, "/auth/join", **body).json()["code"] == "terms_needed"
    assert _post(c, "/auth/join", **body, adult=True, terms_version=1).status_code == 201
    with new_session() as db:
        assert db.execute(select(User.joined_by, User.terms_version).where(User.username == "bor")).one() == (
            "invitation",
            1,
        )


def test_earlier_accounts_are_asked_on_today_and_never_locked_out(
    owner_api: Api, ready: Box, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_user("marko")
    learner = Api(TestClient(create_app()))
    assert learner.login("marko").status_code == 200

    def asked(api: Api) -> list[str]:
        return [i["title"] for i in api.get("/dashboard").json()["attention"] if i["id"] == "terms"]

    assert asked(learner) == ["Read and accept the terms of use"] and asked(owner_api) == []
    assert learner.post("/courses", {"title": "Biology"}).status_code == 201
    assert learner.post("/settings/terms", {"adult": False, "version": 1}).json()["code"] == "terms_needed"
    view = learner.post("/settings/terms", {"adult": True, "version": 1}).json()
    assert view["due"] is False and view["accepted_version"] == 1 and view["accepted_at"]
    assert asked(learner) == []
    monkeypatch.setattr(settings, "terms_version", 2)
    assert asked(learner) == ["The terms of use changed"]
    monkeypatch.setattr(settings, "terms_url", None)
    assert asked(learner) == [] and learner.get("/settings/terms").json()["terms"] is None


def test_the_terms_address_must_be_https() -> None:
    assert Settings(terms_url="").terms_url is None
    assert Settings(terms_url=TERMS).terms_url == TERMS
    for wrong in ("http://example.org/terms", "javascript:alert(1)", "example.org"):
        with pytest.raises(ValueError):
            Settings(terms_url=wrong)


# ---------------------------------------------------------------- accounts nobody uses


def test_empty_accounts_unused_for_60_days_are_marked(owner_api: Api, frozen: FrozenClock) -> None:
    empty, full, new = make_user("empty"), make_user("full"), make_user("recent")
    with new_session() as db:
        db.execute(update(User).values(role="learner", created_at=frozen()).where(User.username != "owner"))
        db.add(Course(user_id=full.id, title="Biology"))
        db.commit()
    frozen.advance(days=59)
    with new_session() as db:
        assert accounts._empty_unused(db) == set()
    frozen.advance(days=2)
    with new_session() as db:
        db.execute(update(User).where(User.id == new.id).values(last_active_at=frozen()))
        db.commit()
        assert accounts._empty_unused(db) == {empty.id}
