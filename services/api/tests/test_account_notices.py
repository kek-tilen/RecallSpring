"""The operator's way into a learner's account (ADR-016 §1 "Getting back in", 2026-12-18): a sign-in link needs the
operator's password or passkey again, the learner is told and can cancel it, History keeps it, and the operator's
phone gets an alert."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from recallspring_api import cli
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AccountNotice, AuditEvent, SignInLink
from recallspring_api.services import alerts, purge

from .conftest import PASSWORD, SUSPEND, Api, FrozenClock
from .test_invitations import NEW_PASSWORD, _learner, _sign_in_link


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    kinds: list[str] = []
    monkeypatch.setattr(alerts, "send", lambda kind, **_: kinds.append(kind) or True)
    return kinds


def _notices(api: Api) -> list[dict[str, Any]]:
    return api.get("/auth/passkeys").json()["notices"]


def _today(api: Api) -> list[str]:
    return [i["title"] for i in api.get("/dashboard").json()["attention"] if i["kind"] == "account"]


def _history(api: Api) -> list[tuple[str, str | None]]:
    items = api.get("/history").json()
    items = items["items"] if isinstance(items, dict) else items
    return [
        (i["text"], i["detail"])
        for i in items
        if i["type"].startswith(("account.", "auth.password_reset", "auth.sign"))
    ]


def _use(code: str) -> Any:
    return TestClient(create_app()).post(
        "/api/v1/auth/sign-in-link/use", json={"code": code, "new_password": NEW_PASSWORD}
    )


def test_a_link_needs_the_operator_confirmed_and_how_they_checked(
    owner_api: Api, frozen: FrozenClock, sent: list[str]
) -> None:
    _, _, user = _learner()
    path = f"/server/accounts/{user.id}/sign-in-link"
    refused = owner_api.post(path, {"checked": "in_person"})
    assert refused.status_code == 403 and refused.json()["code"] == "confirm_required"
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(SignInLink)) == 0
    assert sent == []
    assert _sign_in_link(owner_api, user).status_code == 201
    assert sent == ["sign_in_link"]
    assert owner_api.post(path).status_code == 422  # how they checked is part of the record
    assert owner_api.post(path, {"checked": "a feeling"}).status_code == 422
    frozen.advance(minutes=6)
    assert owner_api.post(path, {"checked": "in_person"}).json()["code"] == "confirm_required"


def test_a_replay_makes_no_second_link_and_shows_no_code(owner_api: Api, sent: list[str]) -> None:
    _, learner, user = _learner()
    assert owner_api.post("/auth/confirm", {"password": PASSWORD}).status_code == 200
    key, path = uuid.uuid4(), f"/server/accounts/{user.id}/sign-in-link"
    assert owner_api.post(path, {"checked": "other"}, key=key).json()["code"]
    assert owner_api.post(path, {"checked": "other"}, key=key).json()["code"] is None
    assert len(_notices(learner)) == 1 and sent == ["sign_in_link"]


def test_the_learner_sees_the_link_and_cancels_it(owner_api: Api, sent: list[str]) -> None:
    _, learner, user = _learner()
    code = _sign_in_link(owner_api, user, "known_channel").json()["code"]
    (notice,) = _notices(learner)
    assert notice["state"] == "waiting" and notice["expires_at"] and "contact they already had" in notice["checked"]
    assert len(_today(learner)) == 1 and _today(owner_api) == []
    assert _history(learner) == [
        (
            "The operator made a link to set a new password",
            "identity check: through a contact they already had",
        )
    ]

    view = learner.post(f"/auth/notices/{notice['id']}/cancel-link")
    assert view.status_code == 200 and view.json()["notices"] == []
    assert _use(code).json()["code"] == "sign_in_link_invalid"
    assert learner.get("/auth/session").status_code == 200  # still signed in, with the old password
    assert learner.login("marko").status_code == 200
    assert _today(learner) == []
    assert [t for t, _ in _history(learner)][0] == "Sign-in link from the operator cancelled"
    assert sent == ["sign_in_link", "sign_in_link_cancelled"]
    assert learner.post(f"/auth/notices/{notice['id']}/cancel-link").status_code == 200  # again: nothing more happens
    assert sent.count("sign_in_link_cancelled") == 1


def test_a_used_link_is_told_even_after_the_waiting_notice_was_closed(owner_api: Api, sent: list[str]) -> None:
    _, learner, user = _learner()
    code = _sign_in_link(owner_api, user).json()["code"]
    (notice,) = _notices(learner)
    assert learner.post(f"/auth/notices/{notice['id']}/close").json()["notices"] == []
    assert _use(code).status_code == 200
    assert learner.login("marko", NEW_PASSWORD).status_code == 200
    (used,) = _notices(learner)
    assert used["id"] == notice["id"] and used["state"] == "used" and used["expires_at"] is None
    assert _today(learner) == ["Your password was set with a link from the operator"]
    late = learner.post(f"/auth/notices/{used['id']}/cancel-link")
    assert late.status_code == 409 and late.json()["code"] == "sign_in_link_used"
    assert len(_notices(learner)) == 1  # a refused cancel closes nothing
    assert learner.post(f"/auth/notices/{used['id']}/close").json()["notices"] == []
    assert _today(learner) == []
    assert "New password set with a link from the operator" in [t for t, _ in _history(learner)]  # History keeps it


def test_a_replaced_or_expired_link_needs_nothing(owner_api: Api, frozen: FrozenClock, sent: list[str]) -> None:
    _, learner, user = _learner()
    _sign_in_link(owner_api, user)
    _sign_in_link(owner_api, user)
    assert len(_notices(learner)) == 1  # only the newest link works
    frozen.advance(hours=25)
    assert learner.login("marko").status_code == 200
    assert _notices(learner) == [] and _today(learner) == []


def test_notices_are_the_learners_own(owner_api: Api, sent: list[str]) -> None:
    _, learner, user = _learner()
    _, other, _ = _learner("sara")
    code = _sign_in_link(owner_api, user).json()["code"]
    (notice,) = _notices(learner)
    for api in (other, owner_api):  # not another learner, and not the operator who made the link
        assert _notices(api) == []
        for action in ("close", "cancel-link"):
            assert api.post(f"/auth/notices/{notice['id']}/{action}").status_code == 404
    assert _history(other) == []
    assert len(_notices(learner)) == 1
    assert _use(code).status_code == 200


def test_a_reset_on_the_server_is_told_too(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    _, learner, _ = _learner()
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: NEW_PASSWORD)
    assert cli.reset_password("marko") == 0
    assert learner.login("marko", NEW_PASSWORD).status_code == 200
    (notice,) = _notices(learner)
    assert notice["state"] == "reset"
    assert learner.post(f"/auth/notices/{notice['id']}/cancel-link").status_code == 404
    assert learner.post(f"/auth/notices/{notice['id']}/close").json()["notices"] == []


def test_the_learner_reads_suspending_in_history(owner_api: Api) -> None:
    _, learner, user = _learner()
    owner_api.post(f"/server/accounts/{user.id}/suspend", SUSPEND)
    owner_api.post(f"/server/accounts/{user.id}/resume")
    assert learner.login("marko").status_code == 200
    assert [t for t, _ in _history(learner)] == [
        "The operator let you sign in again",
        "The operator suspended your account",
    ]
    assert [t for t, _ in _history(owner_api)] == ["Account resumed", "Account suspended"]


def test_an_account_takes_its_notices_with_it(owner_api: Api, sent: list[str]) -> None:
    _, _, user = _learner()
    _sign_in_link(owner_api, user)
    with new_session() as db:
        purge.purge_account(db, user.id)
        db.commit()
        assert db.scalar(select(func.count()).select_from(AccountNotice)) == 0
        made = db.scalar(select(AuditEvent).where(AuditEvent.action == "account.sign_in_link_created"))
        assert made is not None and made.target_id is None and made.details == {}


def test_alerts_about_links_are_not_held_back_for_an_hour(
    owner_api: Api, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    posts: list[str] = []
    monkeypatch.setattr(
        alerts, "_config", lambda: {"url": "https://ntfy.example/x", "on": dict.fromkeys(alerts.KINDS, True)}
    )
    monkeypatch.setattr(alerts, "_state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(alerts, "_post", lambda _url, message: posts.append(message) or True)
    assert alerts.send("sign_in_link") is True
    assert alerts.send("sign_in_link") is False  # a burst within a minute is one alert
    frozen.advance(seconds=61)
    assert alerts.send("sign_in_link") is True
    assert alerts.send("restore_request") is True
    frozen.advance(seconds=61)
    assert alerts.send("restore_request") is False  # the others keep their hour
    assert len(posts) == 3 and all(timedelta(minutes=1) == v for v in alerts.EVERY_KIND.values())
