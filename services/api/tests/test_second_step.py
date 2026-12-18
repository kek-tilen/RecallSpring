"""Two-step sign-in (services/second_step.py): codes, recovery codes, guessing limits and every way into an account."""

from __future__ import annotations

import base64
import inspect
import pathlib
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pyrage
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from recallspring_api import totp
from recallspring_api.ai import keys
from recallspring_api.api import auth
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AccountNotice, AuditEvent, AuthSession, RecoveryCode, SecondStep, User
from recallspring_api.services import mail, second_step

from .conftest import PASSWORD, Api, FrozenClock, make_user
from .softkey import SoftKey, unb64url
from .test_mail import Box, _ana, _post, box  # noqa: F401  (box is the fixture)

LOCAL = "http://localhost:4318"
NEW_PASSWORD = "a much newer passphrase"


@pytest.fixture(autouse=True)
def app() -> Iterator[FastAPI]:
    """One app for every browser of a test: the limits count across them, as on a real server."""
    global APP
    APP = create_app()
    yield APP
    second_step.SETUPS.items.clear()
    second_step.STARTED.items.clear()


APP: FastAPI


def _browser() -> tuple[TestClient, Api]:
    c = TestClient(APP)
    return c, Api(c)


def _secret(key: str) -> bytes:
    return base64.b32decode(key + "=" * (-len(key) % 8))


class Phone:
    """An authenticator app: its secret and the test's clock."""

    def __init__(self, key: str, frozen: FrozenClock) -> None:
        self.secret = _secret(key)
        self.frozen = frozen

    def code(self, shift: int = 0) -> str:
        return totp.code(self.secret, totp.step_at(self.frozen()) + shift)

    def next(self) -> str:
        """A code that was not used yet."""
        self.frozen.advance(seconds=30)
        return self.code()

    def wrong(self) -> str:
        near = {self.code(i) for i in (-1, 0, 1)}
        return next(f"{n:06d}" for n in range(10) if f"{n:06d}" not in near)


def _at(api: Api, path: str, json: Any = None) -> Any:
    """As a browser sends it: with its Origin, which says where passkeys work."""
    return api.client.post(f"/api/v1{path}", json=json, headers={**api.headers(), "Origin": LOCAL})


def _delete(api: Api, path: str) -> Any:
    return api.client.delete(f"/api/v1{path}", headers=api.headers())


def _confirm(api: Api, code: str | None = None) -> Any:
    return api.post("/auth/confirm", {"password": PASSWORD, **({"code": code} if code else {})})


def _turn_on_with_app(api: Api, frozen: FrozenClock) -> tuple[Phone, list[str]]:
    assert _confirm(api).status_code == 200
    start = api.post("/auth/second-step/app")
    assert start.status_code == 200 and start.headers["cache-control"] == "no-store", start.text
    phone = Phone(start.json()["key"], frozen)
    checked = api.post("/auth/second-step/app/check", {"code": phone.code()})
    assert checked.status_code == 200, checked.text
    done = api.post("/auth/second-step/saved")
    assert done.status_code == 200 and done.json()["sign_in"]["second_step"]["on"] is True, done.text
    return phone, checked.json()["recovery_codes"]


def _add_passkey(api: Api) -> SoftKey:
    body = _at(api, "/auth/passkeys/options").json()
    key = SoftKey()
    given = {"challenge_id": body["challenge_id"], "credential": key.create(body["options"], LOCAL)}
    assert _at(api, "/auth/passkeys", given).status_code == 201
    return key


def _turn_on_with_passkey(api: Api) -> tuple[SoftKey, list[str]]:
    assert _confirm(api).status_code == 200
    key = _add_passkey(api)
    codes = _at(api, "/auth/second-step/codes")
    assert codes.status_code == 200, codes.text
    assert api.post("/auth/second-step/saved").status_code == 200
    return key, codes.json()["recovery_codes"]


def _signed_in(c: TestClient) -> bool:
    return c.get("/api/v1/auth/session").status_code == 200


def _code(c: TestClient, code: str) -> Any:
    return _post(c, "/auth/second-step", code=code)


def _row(name: str) -> SecondStep | None:
    with new_session() as db:
        return db.scalar(select(SecondStep).join(User, User.id == SecondStep.user_id).where(User.username == name))


def _state(api: Api) -> dict[str, Any]:
    return api.get("/auth/passkeys").json()["second_step"]


def _notices(api: Api) -> list[str]:
    return [n["state"] for n in api.get("/auth/passkeys").json()["notices"]]


def _today(api: Api) -> list[str]:
    return [i["title"] for i in api.get("/dashboard").json()["attention"]]


def _open_sessions() -> int:
    with new_session() as db:
        return len(db.scalars(select(AuthSession).where(AuthSession.revoked_at.is_(None))).all())


def _at_once(jobs: list[Any]) -> None:
    gate = threading.Barrier(len(jobs))

    def run(job: Any) -> None:
        gate.wait()
        job()

    threads = [threading.Thread(target=run, args=(j,)) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


# ---------------------------------------------------------------- the codes themselves


def test_codes_are_the_ones_of_the_rfcs() -> None:
    secret = b"12345678901234567890"
    hotp = ["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583", "399871", "520489"]
    assert [totp.code(secret, i) for i in range(10)] == hotp  # RFC 4226, appendix D
    for at, expected in {  # RFC 6238, appendix B (SHA-1, eight digits)
        59: "94287082",
        1111111109: "07081804",
        1111111111: "14050471",
        1234567890: "89005924",
        2000000000: "69279037",
        20000000000: "65353130",
    }.items():
        assert totp.code(secret, totp.step_at(datetime.fromtimestamp(at, UTC)), digits=8) == expected


def test_the_clock_of_the_phone_may_be_one_code_off() -> None:
    secret, now = b"12345678901234567890", datetime(2026, 12, 18, 12, 0, 10, tzinfo=UTC)
    step = totp.step_at(now)
    for shift in (-1, 0, 1):
        assert totp.match(secret, totp.code(secret, step + shift), now) == step + shift
    for shift in (-2, 2):
        assert totp.match(secret, totp.code(secret, step + shift), now) is None


def test_the_link_for_the_app_names_the_account_and_the_qr_code_is_plain_rows() -> None:
    secret = totp.new_secret()
    link = totp.uri(secret, "ana b@study.example.org")
    parts = urlsplit(link)
    assert (parts.scheme, parts.netloc) == ("otpauth", "totp") and " " not in link
    assert {k: v[0] for k, v in parse_qs(parts.query).items()} == {
        "secret": totp.typed(secret),
        "issuer": "RecallSpring",
        "algorithm": "SHA1",
        "digits": "6",
        "period": "30",
    }
    assert _secret(totp.typed(secret)) == secret and "=" not in totp.typed(secret)
    rows = totp.qr(link)
    assert len(rows) >= 21 and {len(r) for r in rows} == {len(rows)} and set("".join(rows)) == {"0", "1"}


def test_recovery_codes_are_random_and_forgive_how_they_are_typed() -> None:
    codes = second_step.new_codes()
    assert len(set(codes)) == 10 and all(len(c) == 19 and c.count("-") == 3 for c in codes)
    code = "0123-4567-89AB-CDEF"
    for typed in ("0123456789abcdef", " 0123 4567 89ab cdef ", "Ol23-4567-89ab-cdef", "0I23 4567 89AB-CDEF"):
        assert second_step._digest(typed) == second_step._digest(code)
    assert second_step._digest("1123-4567-89AB-CDEF") != second_step._digest(code)


# ---------------------------------------------------------------- turning it on


def test_nothing_is_on_until_the_codes_are_saved(owner_api: Api, frozen: FrozenClock) -> None:
    assert _state(owner_api) == {"on": False, "required": False}
    refused = owner_api.post("/auth/second-step/app")
    assert refused.status_code == 403 and refused.json()["code"] == "confirm_required"
    _confirm(owner_api)
    assert owner_api.post("/auth/second-step/saved").json()["code"] == "second_step_setup_ended"

    start = owner_api.post("/auth/second-step/app").json()
    phone = Phone(start["key"], frozen)
    assert start["link"].startswith("otpauth://totp/RecallSpring%3Aowner?")
    wrong = owner_api.post("/auth/second-step/app/check", {"code": phone.wrong()})
    assert wrong.status_code == 403 and wrong.json()["code"] == "second_step_wrong"
    assert owner_api.post("/auth/second-step/saved").status_code == 409  # no code from the app yet
    codes = owner_api.post("/auth/second-step/app/check", {"code": phone.code()}).json()["recovery_codes"]
    assert len(codes) == 10 and _row("owner") is None  # shown, not stored

    other, other_api = _browser()
    assert other_api.login("owner").status_code == 200 and _signed_in(other)  # still the password alone
    done = owner_api.post("/auth/second-step/saved").json()
    assert done["signed_out"] == 1 and not _signed_in(other) and _signed_in(owner_api.client)
    assert done["sign_in"]["second_step"]["codes_left"] == 10
    row = _row("owner")
    assert row is not None and row.app_secret is not None
    assert phone.secret not in row.app_secret and totp.typed(phone.secret).encode() not in row.app_secret
    with new_session() as db:
        stored = list(db.scalars(select(RecoveryCode.code_sha256)))
        assert len(stored) == 10 and not set(codes) & set(stored)
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "auth.second_step_on"))
        assert event is not None and event.details == {"with": "app", "signed_out": 1}
    assert _notices(owner_api) == ["second_step_on"]
    assert "Two-step sign-in was turned on" in _today(owner_api)


def test_the_setup_belongs_to_one_session_and_ends(owner_api: Api, frozen: FrozenClock) -> None:
    _confirm(owner_api)
    phone = Phone(owner_api.post("/auth/second-step/app").json()["key"], frozen)
    _, other = _browser()
    other.login("owner")
    assert other.post("/auth/second-step/app/check", {"code": phone.code()}).status_code == 409
    frozen.advance(minutes=second_step.SETUP_MINUTES + 1)
    late = owner_api.post("/auth/second-step/app/check", {"code": phone.code()})
    assert late.status_code == 409 and late.json()["code"] == "second_step_setup_ended"
    assert _row("owner") is None


def test_a_passkey_alone_is_enough_to_turn_it_on(owner_api: Api) -> None:
    _confirm(owner_api)
    none = _at(owner_api, "/auth/second-step/codes")
    assert none.status_code == 409 and none.json()["code"] == "no_passkey_here"
    key, _ = _turn_on_with_passkey(owner_api)
    state = _state(owner_api)
    assert state["on"] and state["app_added_at"] is None and state["codes_left"] == 10

    c, api = _browser()
    asked = _at(api, "/auth/login", {"username": "owner", "password": PASSWORD})
    assert asked.status_code == 202 and asked.json()["second_step"] == {"app": False, "passkey": True}
    assert not _signed_in(c)
    opts = _at(api, "/auth/second-step/passkey/options").json()
    assert [unb64url(x["id"]) for x in opts["options"]["allowCredentials"]] == [key.credential_id]
    given = {"challenge_id": opts["challenge_id"], "credential": key.get(opts["options"], LOCAL)}
    assert _at(api, "/auth/second-step/passkey", given).status_code == 200 and _signed_in(c)
    assert api.get("/auth/passkeys").json()["confirmed_until"]  # both steps just now: it is them for 5 minutes
    # signing in with a passkey alone stays one step
    d, api2 = _browser()
    opts = _at(api2, "/auth/passkey/login/options").json()
    given = {"challenge_id": opts["challenge_id"], "credential": key.get(opts["options"], LOCAL)}
    assert _at(api2, "/auth/passkey/login", given).status_code == 200 and _signed_in(d)


def test_the_last_way_stays_while_it_is_on(owner_api: Api, frozen: FrozenClock) -> None:
    _turn_on_with_passkey(owner_api)
    only = owner_api.get("/auth/passkeys").json()["passkeys"][0]["id"]
    refused = _delete(owner_api, f"/auth/passkeys/{only}")
    assert refused.status_code == 409 and refused.json()["code"] == "last_second_step"
    # with an app as well either may go, but not both
    phone = Phone(owner_api.post("/auth/second-step/app").json()["key"], frozen)
    added = owner_api.post("/auth/second-step/app/check", {"code": phone.code()}).json()
    assert added["recovery_codes"] is None and added["sign_in"]["second_step"]["app_added_at"]
    assert _delete(owner_api, f"/auth/passkeys/{only}").status_code == 200
    app = _delete(owner_api, "/auth/second-step/app")
    assert app.status_code == 409 and app.json()["code"] == "last_second_step"


def test_a_new_app_stops_the_one_before(owner_api: Api, frozen: FrozenClock) -> None:
    old, _ = _turn_on_with_app(owner_api, frozen)
    new = Phone(owner_api.post("/auth/second-step/app").json()["key"], frozen)
    c, api = _browser()
    api.login("owner")
    assert _code(c, old.next()).status_code == 200  # until the new one gave its first code
    assert owner_api.post("/auth/second-step/app/check", {"code": new.next()}).status_code == 200
    d, api2 = _browser()
    api2.login("owner")
    assert _code(d, old.next()).status_code == 403
    assert _code(d, new.code()).status_code == 200


def test_turning_it_off_needs_the_second_step_and_removes_everything(owner_api: Api, frozen: FrozenClock) -> None:
    phone, _ = _turn_on_with_app(owner_api, frozen)
    frozen.advance(minutes=6)
    off = _delete(owner_api, "/auth/second-step")
    assert off.status_code == 403 and off.json()["code"] == "confirm_required"
    half = _confirm(owner_api)
    assert half.status_code == 403 and half.json()["code"] == "second_step_needed"
    assert _confirm(owner_api, phone.next()).status_code == 200
    off = _delete(owner_api, "/auth/second-step")
    assert off.status_code == 200 and off.json()["second_step"] == {"on": False, "required": False}
    with new_session() as db:
        assert db.scalar(select(RecoveryCode.id).limit(1)) is None and db.scalar(select(SecondStep.id)) is None
    c, api = _browser()
    assert api.login("owner").status_code == 200 and _signed_in(c)


# ---------------------------------------------------------------- signing in


def test_the_password_alone_opens_nothing(owner_api: Api, frozen: FrozenClock) -> None:
    phone, _ = _turn_on_with_app(owner_api, frozen)
    c, api = _browser()
    asked = api.login("owner")
    assert asked.status_code == 202 and asked.json() == {"second_step": {"app": True, "passkey": False}, "minutes": 5}
    assert "rs_session" not in c.cookies and not _signed_in(c) and _open_sessions() == 1
    cookie = asked.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/v1/auth/second-step" in cookie

    stranger, _ = _browser()  # the code without this browser's cookie is nothing
    assert _code(stranger, phone.next()).json()["code"] == "second_step_expired"
    assert _code(c, phone.code()).status_code == 200 and _signed_in(c)
    assert _code(c, phone.next()).json()["code"] == "second_step_expired"  # finished: it works once
    with new_session() as db:
        logins = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "auth.login"))
        assert sorted(logins, key=len) == [{}, {"second": "app"}]


def test_a_started_sign_in_ends_after_five_minutes_and_with_a_new_password(owner_api: Api, frozen: FrozenClock) -> None:
    phone, _ = _turn_on_with_app(owner_api, frozen)
    c, api = _browser()
    api.login("owner")
    frozen.advance(minutes=5, seconds=1)
    assert _code(c, phone.code()).json()["code"] == "second_step_expired"
    api.login("owner")
    change = {"current_password": PASSWORD, "new_password": NEW_PASSWORD, "code": phone.next()}
    assert owner_api.post("/auth/password", change).status_code == 200
    assert _code(c, phone.next()).json()["code"] == "second_step_expired"


def test_each_code_works_once(owner_api: Api, frozen: FrozenClock) -> None:
    phone, _ = _turn_on_with_app(owner_api, frozen)
    c, api = _browser()
    api.login("owner")
    used = _code(c, phone.code())  # the code that turned it on
    assert used.status_code == 403 and "already used" in used.json()["message"]
    newer = phone.code(1)
    assert _code(c, newer).status_code == 200
    d, api2 = _browser()
    api2.login("owner")
    frozen.advance(seconds=30)
    assert _code(d, newer).status_code == 403  # still within its time, but used
    assert _code(d, phone.code(-1)).status_code == 403  # and nothing older
    assert _code(d, phone.next()).status_code == 200


def test_five_wrong_codes_end_the_sign_in_and_tell_the_learner(
    box: Box,  # noqa: F811
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    _, ana, _ = _ana(box)
    phone, codes = _turn_on_with_app(ana, frozen)
    box.sent.clear()
    c, api = _browser()
    for _ in range(2):
        assert api.login("ana").status_code == 202
        for _ in range(5):
            assert _code(c, phone.wrong()).json()["code"] == "second_step_wrong"
        assert _code(c, phone.next()).json()["code"] == "second_step_expired"
    # told once a day, however many codes were tried (a refused request leaves the sending to the worker)
    assert box.sent == []
    mail.deliver()
    assert [subject for _, subject, _ in box.sent] == ["Wrong sign-in codes for your RecallSpring account"]
    assert "second_step_guess" in _notices(ana)
    # ten in 15 minutes: the app's codes wait in every browser, recovery codes do not
    d, api2 = _browser()
    api2.login("ana")
    waits = _code(d, phone.next())
    assert waits.status_code == 429 and waits.json()["code"] == "too_many_attempts"
    assert _code(d, codes[0]).status_code == 200


def test_wrong_recovery_codes_end_the_sign_in_too(owner_api: Api, frozen: FrozenClock) -> None:
    _, codes = _turn_on_with_app(owner_api, frozen)
    c, api = _browser()
    api.login("owner")
    for _ in range(5):
        assert _code(c, "0000-0000-0000-0000").json()["code"] == "second_step_wrong"
    assert _code(c, codes[0]).json()["code"] == "second_step_expired"
    assert "second_step_guess" in _notices(owner_api)


def test_fifty_wrong_codes_in_a_row_stop_the_app_until_something_stronger(owner_api: Api, frozen: FrozenClock) -> None:
    phone, codes = _turn_on_with_app(owner_api, frozen)
    with new_session() as db:
        db.execute(update(SecondStep).values(app_failures=49))
        db.commit()
    c, api = _browser()
    api.login("owner")
    assert _code(c, phone.wrong()).status_code == 403
    stopped = _code(c, phone.next())
    assert stopped.status_code == 403 and stopped.json()["code"] == "second_step_stopped"
    assert _state(owner_api)["app_stopped"] is True
    assert _code(c, codes[3].lower().replace("-", " ")).status_code == 200
    assert _state(owner_api)["app_stopped"] is False
    d, api2 = _browser()
    api2.login("owner")
    assert _code(d, phone.next()).status_code == 200


# ---------------------------------------------------------------- recovery codes


def test_a_recovery_code_works_once_and_few_left_are_shown(
    box: Box,  # noqa: F811
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    _, ana, _ = _ana(box)
    _, codes = _turn_on_with_app(ana, frozen)
    box.sent.clear()
    c, api = _browser()
    api.login("ana")
    assert _code(c, codes[0]).status_code == 200
    assert [subject for _, subject, _ in box.sent] == ["A recovery code was used for your RecallSpring account"]
    d, api2 = _browser()
    api2.login("ana")
    again = _code(d, codes[0])
    assert again.status_code == 403 and again.json()["code"] == "second_step_wrong"
    for code in codes[1:7]:
        e, api3 = _browser()
        api3.login("ana")
        assert _code(e, code).status_code == 200
    state = _state(ana)
    assert state["codes_left"] == 3 and state["few_codes"] is True
    titles = _today(ana)
    assert "3 recovery codes left" in titles and titles.count("A recovery code was used to open your account") == 1


def test_new_recovery_codes_replace_the_old_once_saved(owner_api: Api, frozen: FrozenClock) -> None:
    _, old = _turn_on_with_app(owner_api, frozen)
    new = owner_api.post("/auth/second-step/codes").json()["recovery_codes"]
    c, api = _browser()
    api.login("owner")
    assert _code(c, new[0]).status_code == 403  # not saved yet, so the old ones still count
    assert _code(c, old[0]).status_code == 200
    assert owner_api.post("/auth/second-step/saved").json()["signed_out"] == 0
    d, api2 = _browser()
    api2.login("owner")
    assert _code(d, old[1]).status_code == 403
    assert _code(d, new[0]).status_code == 200


def test_uses_at_once_of_one_recovery_code_open_one_session(owner_api: Api, frozen: FrozenClock) -> None:
    _, codes = _turn_on_with_app(owner_api, frozen)
    browsers = [_browser()[0] for _ in range(4)]
    for b in browsers:
        assert Api(b).login("owner").status_code == 202
    results: list[int] = []
    _at_once([lambda b=b: results.append(_code(b, codes[0]).status_code) for b in browsers])
    assert sorted(results) == [200, 403, 403, 403] and _open_sessions() == 2


def test_uses_at_once_of_one_app_code_open_one_session(owner_api: Api, frozen: FrozenClock) -> None:
    phone, _ = _turn_on_with_app(owner_api, frozen)
    browsers = [_browser()[0] for _ in range(4)]
    for b in browsers:
        Api(b).login("owner")
    code, results = phone.next(), []
    _at_once([lambda b=b: results.append(_code(b, code).status_code) for b in browsers])
    assert sorted(results) == [200, 403, 403, 403] and _open_sessions() == 2


def test_turning_it_on_while_someone_signs_in_leaves_no_session_behind(owner_api: Api, frozen: FrozenClock) -> None:
    _confirm(owner_api)
    phone = Phone(owner_api.post("/auth/second-step/app").json()["key"], frozen)
    owner_api.post("/auth/second-step/app/check", {"code": phone.code()})
    browsers = [_browser()[0] for _ in range(6)]
    done: list[int] = []
    _at_once(
        [lambda b=b: Api(b).login("owner") for b in browsers]
        + [lambda: done.append(owner_api.post("/auth/second-step/saved").status_code)]
    )
    assert done == [200] and _signed_in(owner_api.client) and _open_sessions() == 1
    assert not any(_signed_in(b) for b in browsers)


# ---------------------------------------------------------------- confirm it is you, and changing the password


def test_confirming_and_changing_the_password_need_both_steps(owner_api: Api, frozen: FrozenClock) -> None:
    phone, codes = _turn_on_with_app(owner_api, frozen)
    frozen.advance(minutes=6)
    change = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    refused = owner_api.post("/auth/password", change)
    assert refused.status_code == 403 and refused.json()["code"] == "second_step_needed"
    assert owner_api.post("/auth/password", {**change, "code": phone.wrong()}).status_code == 403
    assert owner_api.post("/auth/password", {**change, "code": phone.next()}).status_code == 200
    assert _state(owner_api)["on"] is True  # a new password does not turn it off
    wrong = owner_api.post("/auth/confirm", {"password": "not the password", "code": phone.next()})
    assert wrong.status_code == 401
    ok = owner_api.post("/auth/confirm", {"password": NEW_PASSWORD, "code": codes[0]})
    assert ok.status_code == 200 and ok.json()["confirmed_until"]
    # right after signing in with both steps it is them
    c, api = _browser()
    api.login("owner", NEW_PASSWORD)
    assert _code(c, phone.next()).status_code == 200
    assert api.post("/auth/second-step/codes").status_code == 200


# ---------------------------------------------------------------- links for a new password


def _forgot(mailbox: Box, address: str) -> str:
    c, _ = _browser()
    assert _post(c, "/auth/forgot-password", email=address).status_code == 202
    return mailbox.link(address, "/new-password")


def _use(c: TestClient, path: str, code: str, **more: Any) -> Any:
    return _post(c, f"{path}/use", code=code, new_password=NEW_PASSWORD, **more)


@pytest.mark.parametrize("by", ["email", "operator"])
def test_a_link_for_a_new_password_needs_the_second_step_too(
    by: str,
    box: Box,  # noqa: F811
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    _, ana, user = _ana(box)
    phone, codes = _turn_on_with_app(ana, frozen)
    box.sent.clear()
    if by == "email":
        path, code = "/auth/new-password", _forgot(box, "ana@example.org")
    else:
        _confirm(owner_api)
        path = "/auth/sign-in-link"
        code = owner_api.post(f"/server/accounts/{user.id}/sign-in-link", {"checked": "in_person"}).json()["code"]
    c, _ = _browser()
    status = _post(c, path, code=code).json()
    assert status == {"valid": True, "username": "ana", "second_step": {"app": True, "passkey": False}}
    bare = _use(c, path, code)
    assert bare.status_code == 403 and bare.json()["code"] == "second_step_needed"
    assert _use(c, path, code, second_code=phone.wrong()).json()["code"] == "second_step_wrong"
    assert _post(c, path, code=code).json()["valid"] is True  # neither try used the link
    assert _browser()[1].login("ana").status_code == 202  # nor changed the password
    done = _use(c, path, code, second_code=phone.next() if by == "email" else codes[0])
    assert done.status_code == 200 and _signed_in(c), done.text
    assert not _signed_in(ana.client)
    assert _browser()[1].login("ana", NEW_PASSWORD).status_code == 202
    assert _use(c, path, code, second_code=phone.next()).status_code == 403


def test_a_link_works_with_a_passkey_of_that_account_only(box: Box, owner_api: Api) -> None:  # noqa: F811
    _, ana, _ = _ana(box)
    key, _ = _turn_on_with_passkey(ana)
    other = SoftKey()
    code = _forgot(box, "ana@example.org")
    c, api = _browser()
    assert _at(api, "/auth/new-password", {"code": code}).json()["second_step"] == {"app": False, "passkey": True}

    def given(k: SoftKey) -> dict[str, Any]:
        opts = _at(api, "/auth/new-password/passkey/options", {"code": code}).json()
        return {"challenge_id": opts["challenge_id"], "credential": k.get(opts["options"], LOCAL)}

    body = {"code": code, "new_password": NEW_PASSWORD}
    _confirm(owner_api)
    for wrong_key in (other, _add_passkey(owner_api)):
        wrong = _at(api, "/auth/new-password/use", {**body, "passkey": given(wrong_key)})
        assert wrong.status_code == 401 and not _signed_in(c)
    assert _at(api, "/auth/new-password/use", {**body, "passkey": given(key)}).status_code == 200 and _signed_in(c)


def test_the_operator_gets_a_link_by_email_only_with_the_second_step_on(
    box: Box,  # noqa: F811
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    with new_session() as db:
        db.execute(update(User).values(role="operator", email="owner@example.org", email_confirmed_at=frozen()))
        db.commit()
    c, _ = _browser()
    _post(c, "/auth/forgot-password", email="owner@example.org")
    assert "recallspring reset-password" in box.sent[-1][2]
    phone, _ = _turn_on_with_app(owner_api, frozen)
    code = _forgot(box, "owner@example.org")
    assert _use(c, "/auth/new-password", code).status_code == 403
    assert _use(c, "/auth/new-password", code, second_code=phone.next()).status_code == 200
    # turned off again: an open link of the operator stops working
    code = _forgot(box, "owner@example.org")
    with new_session() as db:
        user = db.scalar(select(User))
        assert user is not None
        second_step.remove(db, user)
        db.commit()
    assert _post(c, "/auth/new-password", code=code).json()["valid"] is False


# ---------------------------------------------------------------- the server's key


def test_without_the_servers_key_app_codes_are_refused_never_let_through(
    owner_api: Api, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone, codes = _turn_on_with_app(owner_api, frozen)
    other = pyrage.x25519.Identity.generate()
    monkeypatch.setattr(keys, "_identity", lambda: other)
    assert _state(owner_api)["app_readable"] is False
    assert "Your authenticator app does not work here any more" in _today(owner_api)
    c, api = _browser()
    api.login("owner")
    refused = _code(c, phone.next())
    assert refused.status_code == 409 and refused.json()["code"] == "app_codes_unreadable" and not _signed_in(c)
    assert _code(c, codes[0]).status_code == 200  # recovery codes do not need the key
    again = Phone(api.post("/auth/second-step/app").json()["key"], frozen)
    assert api.post("/auth/second-step/app/check", {"code": again.code()}).status_code == 200
    assert _state(api)["app_readable"] is True


def test_a_secret_copied_to_another_account_is_useless(owner_api: Api, frozen: FrozenClock) -> None:
    make_user("ana")
    _, ana = _browser()
    ana.login("ana")
    phone, _ = _turn_on_with_app(owner_api, frozen)
    _turn_on_with_app(ana, frozen)
    mine, theirs = _row("owner"), _row("ana")
    assert mine is not None and theirs is not None
    with new_session() as db:
        db.execute(update(SecondStep).where(SecondStep.id == theirs.id).values(app_secret=mine.app_secret))
        db.commit()
    c, api = _browser()
    api.login("ana")
    assert _code(c, phone.next()).json()["code"] == "app_codes_unreadable"


# ---------------------------------------------------------------- nobody forgets it


def test_every_session_starts_where_the_second_step_is_asked_for() -> None:
    """``create_session`` is called in one place, and that place looks for the second step first."""
    src = pathlib.Path(auth.__file__).parents[1]
    callers = [p.name for p in src.rglob("*.py") if "create_session(" in p.read_text(encoding="utf-8")]
    assert sorted(callers) == ["auth.py", "security.py"]
    body = inspect.getsource(auth._signed_in)
    assert inspect.getsource(auth).count("create_session(") == 1
    assert body.index("second_step.find") < body.index("create_session(")


def test_a_suspended_account_is_not_asked_for_the_second_step(owner_api: Api, frozen: FrozenClock) -> None:
    make_user("ana")
    _, ana = _browser()
    ana.login("ana")
    phone, _ = _turn_on_with_app(ana, frozen)
    c, api = _browser()
    api.login("ana")
    with new_session() as db:
        db.execute(update(User).where(User.username == "ana").values(suspended_at=frozen()))
        db.commit()
    late = _code(c, phone.next())  # suspended between the two steps
    assert late.json()["code"] == "account_suspended" and not _signed_in(c)
    assert api.login("ana").json()["code"] == "account_suspended"


def test_another_site_cannot_finish_a_sign_in(owner_api: Api, frozen: FrozenClock) -> None:
    phone, _ = _turn_on_with_app(owner_api, frozen)
    c, api = _browser()
    api.login("owner")
    r = c.post("/api/v1/auth/second-step", json={"code": phone.next()}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "cross_site" and not _signed_in(c)


def test_messages_name_no_code_and_go_only_to_the_account(
    box: Box,  # noqa: F811
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    _, ana, user = _ana(box)
    phone, codes = _turn_on_with_app(ana, frozen)
    assert [subject for _, subject, _ in box.sent] == ["Two-step sign-in is on for your RecallSpring account"]
    to, _, text = box.sent[0]
    assert to == "ana@example.org" and totp.typed(phone.secret) not in text
    assert not any(c in text for c in codes)
    with new_session() as db:
        assert list(db.scalars(select(AccountNotice.kind).where(AccountNotice.user_id == user.id))) == [
            "second_step_on"
        ]
