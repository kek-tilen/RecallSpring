"""Invitations, the accounts view, suspending and sign-in links (ADR-016 §1 and §3a, 2026-12-06).

The operator lets people in with a single-use link and sees which account each link made; sees the accounts but not
their material; suspends and resumes; and gives a learner who forgot their password a one-time sign-in link."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api import clock
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, ConnectorToken, Invitation, User
from recallspring_api.services import accounts

from .conftest import PASSWORD, SUSPEND, Api, make_user

NEW_PASSWORD = "a brand new passphrase here"


def _invite(operator: Api, note: str | None = "Ana (biology group)") -> dict[str, Any]:
    r = operator.post("/server/invitations", {"note": note})
    assert r.status_code == 201, r.text
    return r.json()


def _join(code: str, username: str = "ana.b") -> tuple[TestClient, Any]:
    client = TestClient(create_app())
    r = client.post(
        "/api/v1/auth/join",
        json={"code": code, "username": username, "password": PASSWORD, "timezone": "Europe/Ljubljana"},
    )
    return client, r


def _learner(name: str = "marko") -> tuple[TestClient, Api, User]:
    user = make_user(name)
    client = TestClient(create_app())
    api = Api(client)
    assert api.login(name).status_code == 200
    return client, api, user


def _sign_in_link(operator: Api, user: User, checked: str = "in_person") -> Any:
    assert operator.post("/auth/confirm", {"password": PASSWORD}).status_code == 200
    return operator.post(f"/server/accounts/{user.id}/sign-in-link", {"checked": checked})


def test_an_invitation_makes_one_account_and_records_which(owner_api: Api) -> None:
    key = "6a1f6f0e-5d4c-4b7a-9d1e-0c0ffee00001"
    made = owner_api.post("/server/invitations", {"note": "Ana (biology group)"}, key=key).json()
    code = made["code"]
    assert made["state"] == "waiting" and made["note"] == "Ana (biology group)" and len(code) >= 32
    again = owner_api.post("/server/invitations", {"note": "Ana (biology group)"}, key=key)
    assert again.json()["code"] is None  # shown once: a replay does not show it again
    with new_session() as db:
        row = db.scalar(select(Invitation))
        assert row is not None and code not in (row.code_sha256 or "")  # only the hash is kept

    anonymous = TestClient(create_app())
    assert anonymous.post("/api/v1/auth/invitation", json={"code": code}).json() == {
        "valid": True,
        "cloud": False,
        "email": "none",
        "address": None,
    }
    client, r = _join(code)
    assert r.status_code == 201, r.text
    assert r.json()["user"]["operator"] is False
    assert client.get("/api/v1/auth/session").status_code == 200  # signed in right away

    listed = owner_api.get("/server/invitations").json()["items"]
    assert listed[0]["state"] == "used" and listed[0]["used_by"] == "ana.b"
    ana = next(a for a in owner_api.get("/server/accounts").json()["items"] if a["username"] == "ana.b")
    assert ana["invited"] is True and ana["invitation_note"] == "Ana (biology group)"
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == "ana.b"))
        row = db.scalar(select(Invitation))
        assert user is not None and row is not None and row.used_by == user.id and user.role == "learner"
        actions = set(db.scalars(select(AuditEvent.action)))
    assert {"invite.created", "invite.used", "user.created"} <= actions

    _, second = _join(code, "someone.else")
    assert second.status_code == 403 and second.json()["code"] == "invitation_invalid"
    assert anonymous.post("/api/v1/auth/invitation", json={"code": code}).json()["valid"] is False


def test_withdrawn_expired_and_unknown_links_make_no_account(owner_api: Api) -> None:
    withdrawn = _invite(owner_api)
    assert owner_api.post(f"/server/invitations/{withdrawn['id']}/withdraw").json()["state"] == "withdrawn"
    expired = _invite(owner_api, None)
    with new_session() as db:
        row = db.get(Invitation, expired["id"])
        assert row is not None
        row.expires_at = clock.now() - timedelta(minutes=1)
        db.commit()
    for code in (withdrawn["code"], expired["code"], "not-a-real-code"):
        _, r = _join(code)
        assert r.status_code == 403 and r.json()["code"] == "invitation_invalid"
    with new_session() as db:
        assert db.scalar(select(User).where(User.username == "ana.b")) is None
    states = {i["id"]: i["state"] for i in owner_api.get("/server/invitations").json()["items"]}
    assert states == {withdrawn["id"]: "withdrawn", expired["id"]: "expired"}


def test_a_sign_in_name_is_taken_whatever_its_case(owner_api: Api) -> None:
    code = _invite(owner_api)["code"]
    _, r = _join(code, "OWNER")
    assert r.status_code == 409 and r.json()["code"] == "username_taken"
    _, ok = _join(code, "ana.b")  # the invitation is still good after a refused name
    assert ok.status_code == 201


def test_only_the_operator_manages_invitations_and_accounts(owner_api: Api) -> None:
    client, learner, _ = _learner()
    with client:
        for path in ("/server", "/server/invitations", "/server/accounts"):
            r = learner.get(path)
            assert r.status_code == 403 and r.json()["code"] == "operator_only", path
        r = learner.post("/server/invitations", {"note": None})
        assert r.status_code == 403 and r.json()["code"] == "operator_only"
    accounts_seen = owner_api.get("/server/accounts").json()["items"]
    assert [a["username"] for a in accounts_seen] == ["owner", "marko"]
    assert set(accounts_seen[1]) == {
        "id",
        "username",
        "operator",
        "created_at",
        "last_active_at",
        "bytes",
        "near_limit",
        "suspended_at",
        "suspension",
        "invited",
        "invitation_note",
        "second_step",
        "second_step_removal_at",
        "joined_by",
        "empty_unused",
    }  # nothing of their material
    assert accounts_seen[1]["last_active_at"] is not None  # the learner just used RecallSpring


def test_invitations_stop_when_the_server_is_full(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "max_accounts", 2)
    _invite(owner_api)  # owner + one open invitation = 2
    r = owner_api.post("/server/invitations", {"note": None})
    assert r.status_code == 409 and r.json()["code"] == "invitations_stopped"
    assert r.json()["details"]["reason"] == "accounts_full"
    assert owner_api.get("/server").json()["invitations"]["stopped"] == "accounts_full"

    monkeypatch.setattr(settings, "max_accounts", None)
    monkeypatch.setattr(accounts, "learners_disk", lambda: accounts.Disk(used=81, total=100))
    r = owner_api.post("/server/invitations", {"note": None})
    assert r.status_code == 409 and r.json()["details"]["reason"] == "disk_full"
    kinds = [i["kind"] for i in owner_api.get("/dashboard").json()["attention"]]
    assert "server_disk" in kinds

    monkeypatch.setattr(accounts, "learners_disk", lambda: accounts.Disk(used=50, total=100))
    assert owner_api.get("/server").json()["disk"]["state"] == "ok"
    assert "server_disk" not in [i["kind"] for i in owner_api.get("/dashboard").json()["attention"]]


def test_suspend_ends_everything_and_resume_lets_them_back(owner_api: Api) -> None:
    client, learner, user = _learner()
    with client:
        token = learner.post("/settings/connector/tokens", {"label": "Claude Desktop"}).json()["token"]
        r = owner_api.post(f"/server/accounts/{user.id}/suspend", SUSPEND)
        assert r.status_code == 200 and r.json()["suspended_at"] is not None
        assert learner.get("/auth/session").status_code == 401  # signed out everywhere
        again = learner.login("marko")  # only to take their data and go (test_suspension.py)
        assert again.status_code == 200 and again.json()["user"]["suspended"] is True
        hello = client.get("/api/v1/connector/hello", headers={"Authorization": f"Bearer {token}"})
        assert hello.status_code == 401
        with new_session() as db:
            assert all(t.revoked_at is not None for t in db.scalars(select(ConnectorToken)))
        assert owner_api.post(f"/server/accounts/{user.id}/resume").json()["suspended_at"] is None
        assert learner.login("marko").status_code == 200
    me = owner_api.get("/auth/session").json()["user"]["id"]
    own = owner_api.post(f"/server/accounts/{me}/suspend", SUSPEND)
    assert own.status_code == 409 and own.json()["code"] == "operator_account"


def test_a_sign_in_link_sets_a_new_password_once(owner_api: Api) -> None:
    client, learner, user = _learner()
    with client:
        made = _sign_in_link(owner_api, user)
        assert made.status_code == 201
        code = made.json()["code"]
        newer = _sign_in_link(owner_api, user).json()["code"]
        anonymous = TestClient(create_app())
        old = anonymous.post("/api/v1/auth/sign-in-link", json={"code": code}).json()
        assert old == {"valid": False, "username": None, "second_step": None}  # a new link replaces the earlier one
        assert anonymous.post("/api/v1/auth/sign-in-link", json={"code": newer}).json() == {
            "valid": True,
            "username": "marko",
            "second_step": None,
        }
        used = anonymous.post("/api/v1/auth/sign-in-link/use", json={"code": newer, "new_password": NEW_PASSWORD})
        assert used.status_code == 200 and used.json()["user"]["username"] == "marko"
        assert learner.get("/auth/session").status_code == 401  # the earlier session ended
        assert learner.login("marko").status_code == 401
        assert learner.login("marko", NEW_PASSWORD).status_code == 200
        again = anonymous.post("/api/v1/auth/sign-in-link/use", json={"code": newer, "new_password": PASSWORD})
        assert again.status_code == 403 and again.json()["code"] == "sign_in_link_invalid"
    me = owner_api.get("/auth/session").json()["user"]["id"]
    own = owner_api.post(f"/server/accounts/{me}/sign-in-link", {"checked": "other"})
    assert own.status_code == 409 and own.json()["code"] == "operator_account"


def test_wrong_codes_are_limited(owner_api: Api) -> None:
    anonymous = TestClient(create_app())
    statuses = [
        anonymous.post("/api/v1/auth/invitation", json={"code": f"wrong-{n}"}).status_code
        for n in range(get_settings().login_max_failures + 1)
    ]
    assert statuses[-1] == 429
