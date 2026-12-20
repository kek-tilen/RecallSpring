"""A suspended learner reads why, takes a copy of their data or deletes the account, and nothing else; the operator
gives a reason, can close an account completely, and deletes one only after 14 days (services/suspension.py)."""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from recallspring_api import clock
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, AuthSession, Export, Passkey, Suspension, User
from recallspring_api.services import mail, purge, suspension

from .conftest import PASSWORD, SUSPEND, Api, FrozenClock
from .test_invitations import NEW_PASSWORD, _learner, _sign_in_link
from .test_isolation import NOT_IDS, _operations
from .test_mail import Box, _ana, _set_address, box  # noqa: F401
from .test_new_password import _forgot

REASON = "Exam papers of another school were shared from this account."
WHY = {"ground": "not_allowed", "reason": REASON}

# Everything a suspended learner may call with their session. A new line here is a decision, not a fix for a test.
OPEN = {
    ("GET", "/api/v1/auth/session"),
    ("GET", "/api/v1/auth/suspension"),
    ("GET", "/api/v1/auth/passkeys"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/confirm"),
    ("POST", "/api/v1/auth/confirm/passkey/options"),
    ("POST", "/api/v1/auth/confirm/passkey"),
    ("GET", "/api/v1/exports"),
    ("POST", "/api/v1/exports"),
    ("POST", "/api/v1/exports/{export_id}/cancel"),
    ("GET", "/api/v1/exports/{export_id}/download"),
    ("POST", "/api/v1/settings/account/delete"),
}


def _confirm(api: Api) -> None:
    assert api.post("/auth/confirm", {"password": PASSWORD}).status_code == 200


def _suspend(owner: Api, user: User, **more: Any) -> dict[str, Any]:
    r = owner.post(f"/server/accounts/{user.id}/suspend", {**WHY, **more})
    assert r.status_code == 200, r.text
    return r.json()


def _plan(owner: Api, user: User, **more: Any) -> Any:
    _confirm(owner)
    return owner.post(f"/server/accounts/{user.id}/plan-deletion", {"username": user.username, **more})


def _account(owner: Api, user: User) -> dict[str, Any]:
    return next(a for a in owner.get("/server/accounts").json()["items"] if a["id"] == str(user.id))


# ---------------------------------------------------------------- what a suspended learner can do


def test_only_the_way_out_is_open(owner_api: Api) -> None:
    """Every route of the API, as a suspended learner who signed in: refused, unless it is in OPEN."""
    client, learner, user = _learner()
    _suspend(owner_api, user)
    assert learner.login("marko").status_code == 200
    stranger = TestClient(create_app())
    wrong, checked = [], 0
    for method, path, _ in _operations():
        if not path.startswith("/api/v1/") or path.startswith(("/api/v1/connector/", "/api/v1/transcriber/")):
            continue
        if (method, path) == ("POST", "/api/v1/auth/logout"):
            continue
        url = re.sub(r"{(\w+)}", lambda m: "1" if m[1] in NOT_IDS else str(uuid.uuid4()), path)
        public = stranger.request(method, url, json={})
        if public.status_code != 401 or public.json()["code"] != "not_authenticated":
            continue  # open to everyone, signed in or not
        checked += 1
        r = client.request(method, url, json={}, headers=learner.headers())
        refused = r.status_code == 403 and r.json()["code"] == "account_suspended"
        if refused == ((method, path) in OPEN):
            wrong.append(f"{method} {path} -> {r.status_code} {r.text[:120]}")
    assert wrong == [], "\n".join(wrong)
    assert checked > 200  # the sweep really went over the API
    assert learner.post("/auth/logout").status_code == 204


def test_assistants_and_transcribers_stay_out(owner_api: Api) -> None:
    client, learner, user = _learner()
    token = learner.post("/settings/connector/tokens", {"label": "Claude Desktop"}).json()["token"]
    _suspend(owner_api, user)
    learner.login("marko")
    for method, path, _ in _operations():
        if path.startswith("/api/v1/connector/"):
            url = re.sub(r"{(\w+)}", lambda m: str(uuid.uuid4()), path)
            r = client.request(method, url, json={}, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 401, (method, path, r.text)


def test_the_page_says_why_and_lets_them_take_their_data(owner_api: Api) -> None:
    _, learner, user = _learner()
    assert learner.get("/auth/suspension").json() == {"suspension": None}
    _suspend(owner_api, user)
    learner.login("marko")
    assert learner.get("/auth/session").json()["user"]["suspended"] is True
    why = learner.get("/auth/suspension").json()["suspension"]
    assert why["reason"] == REASON and why["ground_text"] == suspension.GROUNDS["not_allowed"]
    assert why["delete_at"] is None
    body = {"course_ids": None, "destination": "download"}
    _confirm(learner)
    made = learner.post("/exports", body)
    assert made.status_code in (200, 201, 202), made.text
    with new_session() as db:
        assert db.scalar(select(func.count(Export.id)).where(Export.user_id == user.id)) == 1
    to_drive = learner.post("/exports", {**body, "destination": "drive"})
    assert to_drive.status_code in (409, 422)  # nothing is sent anywhere for them


def test_they_can_delete_the_account_themselves(owner_api: Api) -> None:
    _, learner, user = _learner()
    _suspend(owner_api, user)
    learner.login("marko")
    assert learner.post("/settings/account/delete", {"username": "marko"}).json()["code"] == "confirm_required"
    _confirm(learner)
    assert learner.post("/settings/account/delete", {"username": "marko"}).status_code == 204
    purge.run_due()
    with new_session() as db:
        assert db.get(User, user.id) is None
        assert db.scalar(select(func.count(Suspension.id))) == 0  # the reason goes with the account


def test_resuming_opens_the_page_that_is_on_screen(owner_api: Api) -> None:
    _, learner, user = _learner()
    _suspend(owner_api, user)
    learner.login("marko")
    assert learner.get("/dashboard").status_code == 403
    assert owner_api.post(f"/server/accounts/{user.id}/resume").json()["suspended_at"] is None
    assert learner.get("/auth/session").json()["user"]["suspended"] is False
    assert learner.get("/dashboard").status_code == 200
    assert learner.get("/auth/suspension").json() == {"suspension": None}


# ---------------------------------------------------------------- the operator says why


def test_a_reason_is_needed_and_kept(owner_api: Api) -> None:
    _, learner, user = _learner()
    path = f"/server/accounts/{user.id}/suspend"
    for bad in (
        {},
        {"ground": "other"},
        {"ground": "other", "reason": "   too    "},
        {"ground": "x", "reason": REASON},
    ):
        assert owner_api.post(path, bad).status_code == 422
    assert learner.get("/auth/session").json()["user"]["suspended"] is False
    seen = _suspend(owner_api, user)["suspension"]
    assert seen == {"ground": "not_allowed", "reason": REASON, "closed": False, "delete_at": None}
    twice = owner_api.post(path, WHY)
    assert twice.status_code == 409 and twice.json()["code"] == "already_suspended"
    assert learner.post(path, WHY).status_code in (401, 403)
    with new_session() as db:
        logged = db.scalar(select(AuditEvent).where(AuditEvent.action == "account.suspended"))
        assert logged is not None and REASON not in str(logged.details)  # the audit outlives the account


def test_the_message_has_the_reason_and_the_way_to_disagree(owner_api: Api, box: Box) -> None:  # noqa: F811
    _, learner, user = _ana(box)
    _suspend(owner_api, user)
    subject, body = box.to("ana@example.org")[-1]
    assert subject == "Your RecallSpring account is suspended"
    for part in (
        REASON,
        suspension.GROUNDS["not_allowed"],
        "A person decided this",
        "export your data",
        "do not agree",
    ):
        assert part in body
    learner.login("ana")
    _confirm(learner)
    assert learner.post("/exports", {"course_ids": None, "destination": "download"}).is_success
    mail.deliver()  # the worker sends this one
    told = box.to("ana@example.org")[-1][1]  # what they can still do, not "change your password in Settings"
    assert "suspended RecallSpring account ana" in told and "write to the operator at once" in told
    _forgot("ana@example.org")  # they may have forgotten the password: the export still needs it
    assert "/new-password#" in box.to("ana@example.org")[-1][1]


# ---------------------------------------------------------------- somebody else got in


def test_a_closed_account_opens_for_nobody(owner_api: Api, box: Box) -> None:  # noqa: F811
    _, thief, user = _ana(box)
    _suspend(owner_api, user, closed=True)
    assert "Nobody can sign in" in box.to("ana@example.org")[-1][1]
    assert _plan(owner_api, user).status_code == 200  # the message does not offer what is not possible
    message = box.to("ana@example.org")[-1][1]
    assert "write to the operator before that day" in message and "can still sign in" not in message
    r = thief.login("ana")
    assert r.status_code == 403 and r.json()["code"] == "account_suspended"
    with new_session() as db:  # also a session that was somehow left
        db.execute(update(AuthSession).where(AuthSession.user_id == user.id).values(revoked_at=None))
        db.commit()
    for path in ("/auth/session", "/auth/suspension", "/exports"):
        assert thief.get(path).json()["code"] == "account_suspended", path


def test_resuming_after_a_theft_leaves_only_the_operators_link(owner_api: Api, box: Box) -> None:  # noqa: F811
    _, thief, user = _ana(box)
    _set_address(thief, box, "thief@example.net")
    with new_session() as db:
        db.add(
            Passkey(
                user_id=user.id,
                credential_id=b"x" * 16,
                public_key=b"y",
                sign_count=0,
                name="Theirs",
                rp_id="localhost",
            )
        )
        db.commit()
    _suspend(owner_api, user, closed=True)
    assert owner_api.post(f"/server/accounts/{user.id}/resume", {"new_password": True}).status_code == 200
    assert thief.login("ana").status_code == 401
    with new_session() as db:
        assert db.scalar(select(func.count(Passkey.id)).where(Passkey.user_id == user.id)) == 0
    _forgot("thief@example.net")  # the address may be theirs: no link for a new password goes there
    assert "/new-password#" not in box.to("thief@example.net")[-1][1]
    code = _sign_in_link(owner_api, user).json()["code"]
    used = TestClient(create_app()).post(
        "/api/v1/auth/sign-in-link/use", json={"code": code, "new_password": NEW_PASSWORD}
    )
    assert used.status_code == 200


def test_an_account_suspended_without_a_reason_stays_closed(owner_api: Api) -> None:
    """As it was before migration 0082."""
    _, learner, user = _learner()
    with new_session() as db:
        db.execute(update(User).where(User.id == user.id).values(suspended_at=clock.now()))
        db.commit()
    assert learner.login("marko").json()["code"] == "account_suspended"
    assert _account(owner_api, user)["suspension"] is None
    no_reason = _plan(owner_api, user)
    assert no_reason.status_code == 422 and no_reason.json()["code"] == "reason_needed"
    assert _plan(owner_api, user, suspend=WHY).status_code == 200
    assert learner.login("marko").status_code == 200  # now they may take a copy before the day


# ---------------------------------------------------------------- deleted after 14 days


def test_deleting_waits_14_days_and_reminds(owner_api: Api, box: Box, frozen: FrozenClock) -> None:  # noqa: F811
    _, learner, user = _ana(box)
    path = f"/server/accounts/{user.id}/plan-deletion"
    assert owner_api.post(path, {"username": "ana", "suspend": WHY}).json()["code"] == "confirm_required"
    assert _plan(owner_api, user).json()["code"] == "reason_needed"
    _confirm(owner_api)
    assert owner_api.post(path, {"username": "bor", "suspend": WHY}).json()["code"] == "confirm_mismatch"
    planned = _plan(owner_api, user, suspend=WHY)
    assert planned.status_code == 200 and planned.json()["suspended_at"] is not None
    assert len(box.to("ana@example.org")) == 1  # one message, with the reason and the day
    assert (
        "will be deleted on 3 December 2026" in box.to("ana@example.org")[0][1]
        and REASON in box.to("ana@example.org")[0][1]
    )
    assert _plan(owner_api, user).json()["code"] == "deletion_planned"

    frozen.advance(days=10, hours=23)
    assert suspension.run_due() == 0
    frozen.advance(hours=1)
    assert suspension.run_due() == 1 and suspension.run_due() == 0  # once
    mail.deliver()
    assert box.to("ana@example.org")[-1][0] == "Your RecallSpring account will be deleted on 3 December 2026"
    learner.login("ana")
    assert learner.get("/auth/suspension").json()["suspension"]["delete_at"].startswith("2026-12-03")

    frozen.advance(days=2, hours=23)
    assert suspension.run_due() == 0
    frozen.advance(hours=1)
    assert suspension.run_due() == 1
    mail.deliver()
    assert "being deleted" in box.to("ana@example.org")[-1][0]
    assert learner.get("/auth/session").status_code == 401
    purge.run_due()
    with new_session() as db:
        assert db.get(User, user.id) is None


def test_a_server_that_was_off_still_gives_time_after_the_reminder(owner_api: Api, frozen: FrozenClock) -> None:
    _, _, user = _learner()
    assert _plan(owner_api, user, suspend=WHY).status_code == 200
    frozen.advance(days=20)  # nobody could export meanwhile
    assert suspension.run_due() == 1 and suspension.run_due() == 0
    frozen.advance(days=2)
    assert suspension.run_due() == 1


@pytest.mark.parametrize("how", ["keep", "resume"])
def test_the_operator_can_take_it_back(owner_api: Api, box: Box, frozen: FrozenClock, how: str) -> None:  # noqa: F811
    _, _, user = _ana(box)
    _suspend(owner_api, user)
    box.sent.clear()
    assert _plan(owner_api, user).status_code == 200  # suspended before: the reason stays
    assert REASON in box.to("ana@example.org")[-1][1]
    r = owner_api.post(f"/server/accounts/{user.id}/{how}")
    assert r.status_code == 200
    assert (r.json()["suspended_at"] is None) is (how == "resume")
    subject = box.to("ana@example.org")[-1][0]
    assert subject == (
        "Your RecallSpring account works again" if how == "resume" else "Your RecallSpring account will not be deleted"
    )
    frozen.advance(days=30)
    assert suspension.run_due() == 0
    again = owner_api.post(f"/server/accounts/{user.id}/keep")
    assert again.status_code == 409 and again.json()["code"] == "deletion_not_planned"


def test_at_once_only_for_a_reason(owner_api: Api, box: Box) -> None:  # noqa: F811
    _, _, user = _ana(box)
    _confirm(owner_api)
    path = f"/server/accounts/{user.id}/delete"
    assert owner_api.post(path, {"username": "ana"}).status_code == 422
    silent = owner_api.post(path, {"username": "ana", "why": "law"})
    assert silent.status_code == 422 and silent.json()["code"] == "reason_needed"
    with new_session() as db:
        kept = db.get(User, user.id)
        assert kept is not None and kept.deleted_at is None
    assert owner_api.post(path, {"username": "ana", "why": "law", "reason": REASON}).status_code == 204
    mail.deliver()
    assert REASON in box.to("ana@example.org")[-1][1]
    with new_session() as db:
        logged = db.scalar(select(AuditEvent).where(AuditEvent.action == "account.deleted"))
        assert logged is not None and logged.details["why"] == "law" and REASON not in str(logged.details)


def test_the_operator_is_never_suspended_or_deleted(owner_api: Api) -> None:
    me = owner_api.get("/auth/session").json()["user"]["id"]
    _confirm(owner_api)
    for path, body in (
        ("suspend", SUSPEND),
        ("plan-deletion", {"username": "owner", "suspend": SUSPEND}),
        ("keep", None),
    ):
        r = owner_api.post(f"/server/accounts/{me}/{path}", body)
        assert r.status_code == 409 and r.json()["code"] == "operator_account", path


def test_a_restored_server_deletes_nobody_by_itself(owner_api: Api, frozen: FrozenClock) -> None:
    """The plan may have been taken back after the backup (services/recovery.py)."""
    from recallspring_api.db import get_engine
    from recallspring_api.services import recovery

    _, learner, user = _learner()
    assert _plan(owner_api, user, suspend=WHY).status_code == 200
    recovery.prepare(get_engine(), {})
    with new_session() as db:
        row = db.scalar(select(Suspension).where(Suspension.user_id == user.id))
        assert row is not None and row.delete_at is None and row.reason == REASON
    frozen.advance(days=30)
    assert suspension.run_due() == 0
