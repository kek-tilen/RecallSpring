"""The operator's side of two-step sign-in: a Cloud server's pages need it, taking it off a learner waits 72 hours and
can be stopped, and the operator who lost everything uses the server (services/second_step_removal.py)."""

from __future__ import annotations

import io
import threading
from collections.abc import Iterator
from typing import Any

import pyrage
import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from recallspring_api import cli
from recallspring_api.ai import keys
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.models import AuditEvent, SecondStep, SecondStepRemoval, User
from recallspring_api.services import alerts, mail, second_step, second_step_removal

from . import test_second_step as steps
from .conftest import PASSWORD, SUSPEND, Api, FrozenClock, make_user
from .test_mail import Box, _ana, _post, box  # noqa: F401  (box is the fixture)
from .test_second_step import _browser, _confirm, _delete, _row, _signed_in, _state, _turn_on_with_app, _use
from .test_second_step import app as _app

REAL_OPERATOR = True  # conftest.operator_ready
app = _app  # the fixture: one app for every browser of a test


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "deployment", "cloud")


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    kinds: list[str] = []
    monkeypatch.setattr(alerts, "send", lambda kind, **_: kinds.append(kind) or True)
    return kinds


@pytest.fixture
def operator(app: FastAPI) -> Iterator[Api]:
    make_user("owner")
    _, api = _browser()
    assert api.login("owner").status_code == 200
    yield api


# ---------------------------------------------------------------- the server's pages need it

SERVER_PAGES = [
    ("GET", "/server"),
    ("GET", "/server/accounts"),
    ("GET", "/server/invitations"),
    ("POST", "/server/invitations"),
    ("GET", "/server/oauth-apps"),
    ("GET", "/server/restore-requests"),
    ("GET", "/server/alerts"),
    ("GET", "/settings/backup"),
    ("POST", "/settings/backup"),
]


def _try(api: Api, method: str, path: str) -> Any:
    return api.get(path) if method == "GET" else api.post(path, {})


def test_a_cloud_operator_turns_it_on_before_the_servers_pages_open(
    operator: Api, cloud: None, frozen: FrozenClock
) -> None:
    for method, path in SERVER_PAGES:
        r = _try(operator, method, path)
        assert r.status_code == 403 and r.json()["code"] == "second_step_required", (path, r.text)
    # studying and the operator's own settings go on
    assert operator.post("/courses", {"title": "Biology"}).status_code == 201
    assert operator.get("/auth/passkeys").json()["second_step"] == {"on": False, "required": True}
    assert "Turn on two-step sign-in" in _titles(operator)
    _turn_on_with_app(operator, frozen)
    assert operator.get("/server").status_code == 200 and operator.get("/server/accounts").status_code == 200
    assert operator.get("/settings/backup").status_code == 200
    assert "Turn on two-step sign-in" not in _titles(operator)


def test_a_cloud_operator_cannot_turn_it_off_only_replace(operator: Api, cloud: None, frozen: FrozenClock) -> None:
    _turn_on_with_app(operator, frozen)
    assert _state(operator)["required"] is True
    off = _delete(operator, "/auth/second-step")
    assert off.status_code == 409 and off.json()["code"] == "second_step_required"
    last = _delete(operator, "/auth/second-step/app")
    assert last.status_code == 409 and "turn two-step" not in last.json()["message"]
    again = operator.post("/auth/second-step/app").json()
    code = steps.Phone(again["key"], frozen).code()
    assert operator.post("/auth/second-step/app/check", {"code": code}).status_code == 200


def test_on_ones_own_server_it_is_a_choice(operator: Api, frozen: FrozenClock) -> None:
    assert operator.get("/server").status_code == 200
    assert operator.get("/auth/passkeys").json()["second_step"] == {"on": False, "required": False}
    assert "Turn on two-step sign-in" not in _titles(operator)
    _turn_on_with_app(operator, frozen)
    assert _delete(operator, "/auth/second-step").status_code == 200


def test_a_cloud_learner_chooses_and_is_never_the_operator(operator: Api, cloud: None, frozen: FrozenClock) -> None:
    make_user("ana")
    _, ana = _browser()
    ana.login("ana")
    assert ana.get("/server").json()["code"] == "operator_only"
    _turn_on_with_app(ana, frozen)
    assert ana.get("/server").json()["code"] == "operator_only"
    assert _delete(ana, "/auth/second-step").status_code == 200


# ---------------------------------------------------------------- 72 hours


def _titles(api: Api) -> list[str]:
    return [i["title"] for i in api.get("/dashboard").json()["attention"]]


def _notices(api: Api) -> list[dict[str, Any]]:
    return [n for n in api.get("/auth/passkeys").json()["notices"] if n["state"].startswith("removal")]


def _start(operator: Api, user: User, checked: str = "in_person") -> Any:
    return operator.post(f"/server/accounts/{user.id}/second-step-removal", {"checked": checked})


def _waits(operator: Api, name: str) -> str | None:
    items = operator.get("/server/accounts").json()["items"]
    return next(a["second_step_removal_at"] for a in items if a["username"] == name)


def _learner(box: Box, frozen: FrozenClock) -> tuple[Any, Api, User, Any]:  # noqa: F811
    c, ana, user = _ana(box)
    phone, _ = _turn_on_with_app(ana, frozen)
    box.sent.clear()
    return c, ana, user, phone


@pytest.fixture
def ready(operator: Api, frozen: FrozenClock) -> Api:
    """An operator who has two-step sign-in on and just confirmed it is them."""
    _turn_on_with_app(operator, frozen)
    return operator


def test_it_waits_72_hours_then_the_password_alone_signs_in(
    box: Box,  # noqa: F811
    ready: Api,
    frozen: FrozenClock,
    sent: list[str],
) -> None:
    c, ana, user, _ = _learner(box, frozen)
    started = _start(ready, user, "known_channel")
    assert started.status_code == 201, started.text
    assert sent == ["second_step_removal"]
    assert _waits(ready, "ana") == started.json()["due_at"] and _waits(ready, "owner") is None
    [(subject, text)] = box.to("ana@example.org")
    assert "will be turned off" in subject and "72 hours" in text and "through a contact they already had" in text
    [notice] = _notices(ana)
    assert notice["state"] == "removal_waiting" and notice["expires_at"] == started.json()["due_at"]
    assert notice["checked"] == "through a contact they already had"
    assert "The operator is turning off two-step sign-in for your account" in _titles(ana)

    frozen.advance(hours=71, minutes=59)
    assert second_step_removal.run_due() == 0 and _row("ana") is not None
    assert _browser()[1].login("ana").status_code == 202
    _, ana = _browser()  # sessions last a day
    frozen.advance(minutes=1)
    assert second_step_removal.run_due() == 1 and second_step_removal.run_due() == 0
    assert _row("ana") is None and not _signed_in(c)
    mail.deliver()
    assert "The operator turned off two-step sign-in" in box.to("ana@example.org")[-1][1]
    assert ana.login("ana").status_code == 200
    [notice] = _notices(ana)
    assert notice["state"] == "removal_done" and notice["expires_at"] is None
    texts = [i["text"] for i in ana.get("/history").json()]
    assert "Two-step sign-in turned off on the server" in texts
    assert "The operator started turning off your two-step sign-in" in texts
    assert _row("owner") is not None  # nobody else's


def test_the_learner_stops_it_when_signed_in(
    box: Box,  # noqa: F811
    ready: Api,
    frozen: FrozenClock,
    sent: list[str],
) -> None:
    _, ana, user, _ = _learner(box, frozen)
    _start(ready, user)
    [notice] = _notices(ana)
    path = f"/auth/notices/{notice['id']}/stop-removal"
    assert ready.post(path).status_code == 404  # not the operator's notice
    assert ana.post(path).status_code == 200 and _notices(ana) == []
    assert ana.post(path).status_code == 200  # twice is the same
    assert sent == ["second_step_removal", "second_step_removal_stopped"]
    assert _waits(ready, "ana") is None
    frozen.advance(hours=73)
    assert second_step_removal.run_due() == 0 and _row("ana") is not None


def test_whoever_reads_the_mailbox_stops_it_signed_out(
    box: Box,  # noqa: F811
    ready: Api,
    frozen: FrozenClock,
    sent: list[str],
) -> None:
    _, _, user, _ = _learner(box, frozen)
    _start(ready, user)
    code = box.link("ana@example.org", "/from-email")
    c, _ = _browser()
    assert _post(c, "/auth/mail-link", code=code).json()["purpose"] == "cancel_removal"
    assert _waits(ready, "ana") is not None  # opening it changes nothing
    done = _post(c, "/auth/mail-link/use", code=code)
    assert done.json() == {"purpose": "cancel_removal", "done": True, "cancelled": True}
    assert sent[-1] == "second_step_removal_stopped" and _waits(ready, "ana") is None
    frozen.advance(hours=73)
    assert second_step_removal.run_due() == 0

    _confirm_operator(ready, frozen)
    _start(ready, user)  # again, and this time nobody stops it
    code = box.link("ana@example.org", "/from-email")
    frozen.advance(hours=73)
    assert second_step_removal.run_due() == 1
    late = _post(c, "/auth/mail-link/use", code=code)
    assert late.json() == {"purpose": "cancel_removal", "done": False, "cancelled": False}


def _confirm_operator(api: Api, frozen: FrozenClock) -> None:
    """Signs the operator in again with a new app (a day or more went by)."""
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == "owner"))
        assert user is not None
        second_step.remove(db, user)
        db.commit()
    assert api.login("owner").status_code == 200
    _turn_on_with_app(api, frozen)


def test_it_is_refused_where_it_makes_no_sense(operator: Api, frozen: FrozenClock) -> None:
    ana = make_user("ana")
    unconfirmed = _start(operator, ana)
    assert unconfirmed.status_code == 403 and unconfirmed.json()["code"] == "confirm_required"
    assert _confirm(operator).status_code == 200
    assert _start(operator, ana).json()["code"] == "second_step_off"
    _, api = _browser()
    api.login("ana")
    _turn_on_with_app(api, frozen)
    _confirm(operator)
    assert _start(operator, ana, "because").status_code == 422
    assert _start(operator, ana).status_code == 201
    assert _start(operator, ana).json()["code"] == "removal_waiting"
    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "owner"))
        assert owner is not None
    assert _start(operator, owner).json()["code"] == "operator_account"
    assert _start(api, owner).json()["code"] == "operator_only"


def test_the_operator_takes_it_back(operator: Api, frozen: FrozenClock) -> None:
    ana = make_user("ana")
    _, api = _browser()
    api.login("ana")
    _turn_on_with_app(api, frozen)
    _confirm(operator)
    _start(operator, ana)
    path = f"/server/accounts/{ana.id}/second-step-removal/withdraw"
    assert operator.post(path).status_code == 204 and _waits(operator, "ana") is None and _notices(api) == []
    assert operator.post(path).json()["code"] == "removal_not_waiting"


@pytest.mark.parametrize("how", ["turned_off", "suspended"])
def test_it_ends_when_there_is_nothing_left_to_take_off(operator: Api, frozen: FrozenClock, how: str) -> None:
    ana = make_user("ana")
    _, api = _browser()
    api.login("ana")
    _turn_on_with_app(api, frozen)
    _confirm(operator)
    _start(operator, ana)
    if how == "turned_off":
        assert _delete(api, "/auth/second-step").status_code == 200
    else:
        assert operator.post(f"/server/accounts/{ana.id}/suspend", SUSPEND).status_code == 200
        assert _start(operator, ana).json()["code"] == "account_suspended"
    assert _waits(operator, "ana") is None
    frozen.advance(hours=73)
    assert second_step_removal.run_due() == 0


def test_stopping_it_and_the_worker_at_once_never_both(operator: Api, frozen: FrozenClock) -> None:
    ana = make_user("ana")
    _, api = _browser()
    api.login("ana")
    _turn_on_with_app(api, frozen)
    _confirm(operator)
    _start(operator, ana)
    [notice] = _notices(api)
    with new_session() as db:
        db.execute(update(SecondStepRemoval).values(due_at=frozen()))
        db.commit()
    results: dict[str, Any] = {}
    threads = [
        threading.Thread(target=lambda: results.update(stop=api.post(f"/auth/notices/{notice['id']}/stop-removal"))),
        threading.Thread(target=lambda: results.update(done=second_step_removal.run_due())),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if results["done"]:
        # too late, or the session had already ended with the second step
        assert results["stop"].status_code in (401, 409) and _row("ana") is None
    else:
        assert results["stop"].status_code == 200 and _row("ana") is not None


# ---------------------------------------------------------------- on the server


def test_the_operator_who_lost_everything_uses_the_server(
    box: Box,  # noqa: F811
    operator: Api,
    frozen: FrozenClock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with new_session() as db:
        db.execute(update(User).values(email="owner@example.org", email_confirmed_at=frozen()))
        db.commit()
    assert cli.main(["remove-second-step", "--username", "owner"]) == 1
    assert "not on" in capsys.readouterr().err
    _turn_on_with_app(operator, frozen)
    assert operator.get("/server").status_code == 200
    assert cli.main(["remove-second-step", "--username", "Owner"]) == 0
    assert "1 session(s) signed out" in capsys.readouterr().out
    assert _row("owner") is None and not _signed_in(operator.client)
    mail.deliver()
    assert "turned off" in box.to("owner@example.org")[-1][1]
    assert operator.login("owner", PASSWORD).status_code == 200  # the password did not change
    assert operator.get("/server").json()["code"] == "second_step_required"  # and the server waits for a new one
    with new_session() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "account.second_step_removed"))
        assert event is not None and event.actor_id is None
        assert event.details == {"signed_out": 1, "via": "command"}


def test_the_command_is_not_a_way_around_the_72_hours(
    operator: Api, frozen: FrozenClock, capsys: pytest.CaptureFixture[str]
) -> None:
    make_user("ana")
    _, ana = _browser()
    ana.login("ana")
    _turn_on_with_app(ana, frozen)
    assert cli.main(["remove-second-step", "--username", "ana"]) == 1
    assert "72 hours" in capsys.readouterr().err
    assert cli.main(["remove-second-step", "--username", "nobody"]) == 1
    with new_session() as db:
        assert db.scalar(select(SecondStep.id)) is not None


def test_a_new_password_on_the_server_leaves_the_second_step(
    operator: Api, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _turn_on_with_app(operator, frozen)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "a much newer passphrase")
    assert cli.main(["reset-password", "--username", "owner"]) == 0
    assert _browser()[1].login("owner", "a much newer passphrase").status_code == 202


def test_a_sign_in_link_needs_the_second_step_also_while_the_removal_waits(operator: Api, frozen: FrozenClock) -> None:
    ana = make_user("ana")
    _, api = _browser()
    api.login("ana")
    _turn_on_with_app(api, frozen)
    _confirm(operator)
    _start(operator, ana)
    code = operator.post(f"/server/accounts/{ana.id}/sign-in-link", {"checked": "in_person"}).json()["code"]
    c, _ = _browser()
    assert _use(c, "/auth/sign-in-link", code).json()["code"] == "second_step_needed"


def test_a_saved_copy_of_the_servers_key_is_checked_and_never_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = str(keys._identity())

    def check(copy: str) -> int:
        monkeypatch.setattr("sys.stdin", io.StringIO(copy))
        return cli.main(["server-key", "--check", "-"])

    assert cli.main(["server-key"]) == 0
    assert check(f"\ufeff{key}\r\n") == 0
    assert check(str(pyrage.x25519.Identity.generate())) == 1
    assert check("not a key") == 1
    assert cli.main(["server-key", "--check", key]) == 2
    seen = capsys.readouterr()
    assert "AGE-SECRET-KEY-1" not in seen.out and key not in seen.err
    assert "The copy is the key this server uses." in seen.out
