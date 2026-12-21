"""The browser check before a public form sends a message (services/browser_check.py, 2026-12-21): a signed task the
browser solves, each one works once and for five minutes, it gets bigger when the forms are busy, and a field people
never see makes the server answer as usual and send nothing."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from recallspring_api.config import Settings
from recallspring_api.db import new_session
from recallspring_api.models import InvitationRequest, MailMessage, UsedCheck
from recallspring_api.services import browser_check, mail

from .conftest import Api, FrozenClock
from .test_mail import Box, _ana, _invite, _post, _visitor, box  # noqa: F401 - a fixture
from .test_new_password import ANA
from .test_sign_up import _open, ready  # noqa: F401 - a fixture

FORMS = {
    "/auth/sign-up/email": {"email": "new@example.org"},
    "/auth/forgot-password": {"email": ANA},
    "/auth/invitation-request": {"email": "asks@example.org"},
}


@pytest.fixture
def on(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(settings, "public_check", True)
    return settings


def _task(c: TestClient) -> dict[str, Any]:
    r = c.get("/api/v1/auth/check")
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def _solved(c: TestClient) -> str:
    return browser_check.payload_for_test(_task(c))


def _sent() -> int:
    with new_session() as db:
        return db.scalar(select(func.count()).select_from(MailMessage)) or 0


def _used() -> int:
    with new_session() as db:
        return db.scalar(select(func.count()).select_from(UsedCheck)) or 0


def _code(r: Any) -> str:
    return r.json()["code"]


def test_off_by_default_on_a_server_of_one_owner(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    c = _visitor()
    assert c.get("/api/v1/auth/setup").json()["check"] is False
    assert _code(c.get("/api/v1/auth/check")) == "check_off"
    monkeypatch.setattr(settings, "public_check", None)
    monkeypatch.setattr(settings, "deployment", "cloud")
    assert browser_check.on() and c.get("/api/v1/auth/setup").json()["check"] is True
    monkeypatch.setattr(settings, "public_check", False)
    assert not browser_check.on()


def test_every_public_form_needs_a_solved_task(
    on: Settings,
    ready: Box,  # noqa: F811
    owner_api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(on, "deployment", "cloud")  # invitation requests are a Cloud thing
    _ana(ready)
    assert _open(owner_api).status_code == 200
    invited = _invite(owner_api)
    forms = {**FORMS, "/auth/join/email": {"code": invited["code"], "email": "joins@example.org"}}
    before = _sent()
    c = _visitor()
    for path, body in forms.items():
        for check in (None, "", "bm90IGpzb24=", "x" * (browser_check.MAX_PAYLOAD + 1)):
            r = _post(c, path, **body, check=check)
            assert r.status_code == 422, (path, check, r.text)
            assert _code(r) in ("check_failed", "invalid_request"), r.text
    assert _sent() == before and _used() == 0
    for path, body in forms.items():
        r = _post(c, path, **body, check=_solved(c))
        assert r.status_code == 202, (path, r.text)
    assert _used() == 4
    mail.deliver()
    assert len(ready.to("new@example.org")) == 1 and len(ready.to("joins@example.org")) == 1
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(InvitationRequest)) == 1


def test_a_task_works_once_and_for_five_minutes(on: Settings, ready: Box, frozen: FrozenClock, owner_api: Api) -> None:  # noqa: F811
    _ana(ready)
    c = _visitor()
    once = _solved(c)
    assert _post(c, "/auth/forgot-password", email=ANA, check=once).status_code == 202
    again = _post(c, "/auth/forgot-password", email=ANA, check=once)
    assert again.status_code == 422 and _code(again) == "check_failed"
    late = _solved(c)
    frozen.advance(minutes=5, seconds=1)
    r = _post(c, "/auth/forgot-password", email=ANA, check=late)
    assert r.status_code == 422 and _code(r) == "check_expired"


def test_a_changed_task_or_answer_is_refused(on: Settings, ready: Box, owner_api: Api) -> None:  # noqa: F811
    _ana(ready)
    c = _visitor()

    def edited(change: Any) -> str:
        body = json.loads(base64.b64decode(_solved(c)))
        change(body)
        return base64.b64encode(json.dumps(body).encode()).decode()

    def easier(b: dict[str, Any]) -> None:
        b["challenge"]["parameters"]["cost"] += 1  # another task than the one signed

    def later(b: dict[str, Any]) -> None:
        b["challenge"]["parameters"]["data"]["until"] += 3600

    def other_key(b: dict[str, Any]) -> None:
        b["solution"]["derivedKey"] = "00" * 32

    def unsigned(b: dict[str, Any]) -> None:
        del b["challenge"]["signature"]

    for change in (easier, later, other_key, unsigned):
        r = _post(c, "/auth/forgot-password", email=ANA, check=edited(change))
        assert r.status_code == 422 and _code(r) == "check_failed", (change.__name__, r.text)
    assert _used() == 0


def test_a_hidden_field_filled_in_is_answered_as_usual_and_nothing_is_sent(
    on: Settings,
    ready: Box,  # noqa: F811
    owner_api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(on, "deployment", "cloud")
    _ana(ready)
    assert _open(owner_api).status_code == 200
    before = _sent()
    c = _visitor()
    for path, body in FORMS.items():
        r = _post(c, path, **body, check=_solved(c), website="https://spam.example")
        assert r.status_code == 202, (path, r.text)
    asked = _post(c, "/auth/sign-up/email", email="new@example.org", check=_solved(c), website="x")
    assert isinstance(asked.json()["token"], str) and asked.json()["token"]
    assert _sent() == before
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(InvitationRequest)) == 0


def test_tasks_grow_when_the_forms_are_busy_and_used_ones_go_after_an_hour(
    on: Settings, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert [browser_check.factor(n) for n in (0, 29, 30, 59, 60, 10_000)] == [1, 1, 2, 2, 4, 4]
    sizes: list[int] = []
    monkeypatch.setattr(browser_check.secrets, "randbelow", lambda n: sizes.append(n) or 0)
    with new_session() as db:
        browser_check.issue(db)
        for i in range(30):
            db.add(UsedCheck(id=f"{i:064d}", form="sign_up", used_at=frozen()))
        db.commit()
        browser_check.issue(db)
    assert sizes == [on.check_counter, 2 * on.check_counter]
    frozen.advance(minutes=59)
    assert browser_check.run_due() == 0
    frozen.advance(minutes=2)
    assert browser_check.run_due() == 30 and _used() == 0


def test_tasks_are_limited_for_one_address(on: Settings) -> None:
    c = _visitor()
    for _ in range(60):
        assert c.get("/api/v1/auth/check").status_code == 200
    r = c.get("/api/v1/auth/check")
    assert r.status_code == 429 and _code(r) == "too_many_attempts"


def test_the_signing_secret_is_made_once_and_kept_out_of_the_answer(on: Settings) -> None:
    key = browser_check._key()
    assert browser_check._key() == key and len(key) == 32
    task = _task(_visitor())
    text = json.dumps(task)
    assert key.hex() not in text and "counter" not in task["challenge"]["parameters"]
