# ruff: noqa: F811 (app_side and remote are fixtures from test_oauth)
"""OG6 (2026-12-10, migration 0073): the operator's view of apps that sign in, ending their sign-ins and blocking an
app or a return address; and the warning about a proxy that is not trusted."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api import proxy_check
from recallspring_api.cli import oauth_apps_cli
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, OAuthClient
from recallspring_api.services import oauth

from .conftest import Api, make_user
from .test_alerts import TOPIC, Phone, phone  # noqa: F401 - fixture
from .test_oauth import (  # noqa: F401 - fixtures
    CLAUDE_CALLBACK,
    app_side,
    authorize,
    hello,
    pkce,
    query,
    refresh,
    register,
    remote,
    sign_in,
)

OTHER = "https://studyhelper.example.org/callback"


def apps(api: Api) -> dict[str, Any]:
    r = api.get("/server/oauth-apps")
    assert r.status_code == 200, r.text
    return r.json()


def group(view: dict[str, Any], key: str) -> dict[str, Any]:
    return next(g for g in view["groups"] if g["key"] == key)


def actions() -> list[str]:
    with new_session() as db:
        events = db.scalars(select(AuditEvent).order_by(AuditEvent.occurred_at))
        return [e.action for e in events if "oauth." in e.action]


def test_the_operator_sees_apps_grouped_and_never_who(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    sign_in(owner_api, app_side)
    sign_in(owner_api, app_side, OTHER, "Study Helper")
    view = apps(owner_api)
    claude = group(view, "claude")
    assert claude["title"] == "Claude" and claude["known"] and claude["learners"] == 1 and claude["registrations"] == 1
    helper = group(view, "host:studyhelper.example.org")
    assert helper["title"] == "An app calling itself Study Helper" and not helper["known"]
    assert "owner" not in json.dumps(view)  # numbers only, never a learner's name
    assert view["protected_hosts"] == ["claude.ai", "claude.com", "chatgpt.com"]


def test_only_the_operator_manages_apps(owner_api: Api, remote: Any) -> None:
    make_user("second")
    with TestClient(create_app()) as other_client:
        learner = Api(other_client)
        assert learner.login("second").status_code == 200
        assert learner.get("/server/oauth-apps").status_code == 403
        assert learner.post("/server/oauth-apps/blocked-hosts", {"host": "example.org"}).status_code == 403
    r = owner_api.client.post("/api/v1/server/oauth-apps/blocked-hosts", json={"host": "example.org"})
    assert r.status_code == 403  # no CSRF token


def test_ending_a_groups_sign_ins(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    s = sign_in(owner_api, app_side)
    r = owner_api.post("/server/oauth-apps/end", {"group": "claude"})
    assert r.status_code == 200 and r.json()["ended"] == 1
    assert hello(app_side, s["access_token"]).status_code == 401
    assert refresh(app_side, s["client_id"], s["refresh_token"]).status_code == 400
    ended = owner_api.get("/settings/connector").json()["ended_by_operator"]
    assert [(e["assistant"], e["reason"]) for e in ended] == [("claude", "operator_ended")]
    assert "ended by the operator of this server" in json.dumps(owner_api.get("/history").json())
    sign_in(owner_api, app_side)  # connecting again clears the note
    assert owner_api.get("/settings/connector").json()["ended_by_operator"] == []
    assert owner_api.post("/server/oauth-apps/end", {"group": "nothing"}).status_code == 404
    assert "oauth.app_ended" in actions()


def test_a_blocked_app_cannot_sign_in_until_unblocked(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    s = sign_in(owner_api, app_side, OTHER, "Study Helper")
    client_row = group(apps(owner_api), "host:studyhelper.example.org")["clients"][0]["id"]
    r = owner_api.post(f"/server/oauth-apps/clients/{client_row}/block", {})
    assert r.status_code == 200 and r.json()["ended"] == 1
    assert group(r.json(), "host:studyhelper.example.org")["blocked"]
    assert hello(app_side, s["access_token"]).status_code == 401
    page = authorize(app_side, s["client_id"], pkce()[1], OTHER)
    assert page.status_code == 302 and query(page.headers["location"]).get("problem") == "blocked"
    ended = owner_api.get("/settings/connector").json()["ended_by_operator"]
    assert [e["reason"] for e in ended] == ["app_blocked"]
    assert owner_api.post(f"/server/oauth-apps/clients/{client_row}/unblock").status_code == 200
    assert owner_api.get("/settings/connector").json()["ended_by_operator"] == []  # no longer blocked
    page = authorize(app_side, s["client_id"], pkce()[1], OTHER)
    assert "problem" not in query(page.headers["location"])
    assert {"oauth.app_blocked", "oauth.app_unblocked"} <= set(actions())


def test_a_blocked_host_stops_registration_and_sign_in(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    s = sign_in(owner_api, app_side, OTHER, "Study Helper")
    r = owner_api.post("/server/oauth-apps/blocked-hosts", {"host": "https://example.org/anything"})
    assert r.status_code == 200 and r.json()["ended"] == 1  # a parent domain covers its subdomains
    assert [h["host"] for h in r.json()["blocked_hosts"]] == ["example.org"]
    assert hello(app_side, s["access_token"]).status_code == 401
    refused = register(app_side, OTHER, "Again")
    assert refused.status_code == 400 and "blocked" in refused.json()["error_description"]
    assert register(app_side).status_code == 201  # Claude is not touched
    for protected in ("claude.ai", "api.claude.com", "chatgpt.com"):
        assert owner_api.post("/server/oauth-apps/blocked-hosts", {"host": protected}).status_code == 400
    assert owner_api.post("/server/oauth-apps/blocked-hosts", {"host": "not a host"}).status_code == 400
    assert owner_api.post("/server/oauth-apps/blocked-hosts/unblock", {"host": "example.org"}).status_code == 200
    assert register(app_side, OTHER, "Again").status_code == 201
    assert {"oauth.host_blocked", "oauth.host_unblocked"} <= set(actions())


def test_an_unknown_group_is_blocked_and_unblocked_as_a_whole(
    owner_api: Api, app_side: TestClient, remote: Any
) -> None:
    s = sign_in(owner_api, app_side, OTHER, "Study Helper")
    sign_in(owner_api, app_side, OTHER, "Study Helper")
    key = "host:studyhelper.example.org"
    r = owner_api.post("/server/oauth-apps/block", {"group": key, "also_host": True})
    assert r.status_code == 200 and r.json()["ended"] == 2
    assert group(r.json(), key)["blocked"] and [h["host"] for h in r.json()["blocked_hosts"]] == [
        "studyhelper.example.org"
    ]
    assert r.json()["blocked_hosts"][0]["by"] == "operator"
    assert hello(app_side, s["access_token"]).status_code == 401
    for known in ("claude", "chatgpt", "claude_code", "local"):
        assert owner_api.post("/server/oauth-apps/block", {"group": known}).status_code in (400, 404)
    r = owner_api.post("/server/oauth-apps/unblock", {"group": key})
    assert r.status_code == 200 and not group(r.json(), key)["blocked"] and r.json()["blocked_hosts"] == []


def test_the_learners_computers_say_which_assistants(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    sign_in(owner_api, app_side, "http://127.0.0.1:4545/callback", "Codex")
    local = group(apps(owner_api), "local")
    assert local["title"] == "Apps on learners' computers" and local["on_learners_computers"]
    assert local["learners"] == 1 and sum(local["assistants"].values()) == 1


def test_a_code_allowed_before_the_block_cannot_be_exchanged(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    from .test_oauth import allow, exchange, request_id

    client_id = register(app_side, OTHER, "Study Helper").json()["client_id"]
    verifier, challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, client_id, challenge, OTHER)))
    with new_session() as db:
        row = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
        assert row is not None
        row_id = row.id
    owner_api.post(f"/server/oauth-apps/clients/{row_id}/block", {})
    assert exchange(app_side, client_id, back["code"], verifier, OTHER).status_code == 400


def test_housekeeping_keeps_a_blocked_app(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    from datetime import timedelta

    from recallspring_api import clock

    client_id = register(app_side, OTHER, "Never used").json()["client_id"]
    with new_session() as db:
        row = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
        assert row is not None
        row.created_at = clock.now() - timedelta(days=3)
        row.blocked_at = clock.now()
        db.commit()
        oauth.tidy(db)
        db.commit()
        assert db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id)) is not None


def test_the_command_line_lists_and_blocks(
    owner_api: Api, app_side: TestClient, remote: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    sign_in(owner_api, app_side, OTHER, "Study Helper")
    assert oauth_apps_cli("list", None, False) == 0
    out = capsys.readouterr().out
    assert "host:studyhelper.example.org" in out and "Study Helper" in out
    short = next(line.split()[0] for line in out.splitlines() if line.startswith("    "))
    assert oauth_apps_cli("block", short, True) == 0
    assert "Blocked Study Helper" in capsys.readouterr().out
    assert oauth_apps_cli("list", None, False) == 0
    out = capsys.readouterr().out
    assert "[blocked]" in out and "blocked host: studyhelper.example.org" in out
    assert oauth_apps_cli("block-host", "claude.ai", False) == 1
    assert oauth_apps_cli("block", None, False) == 2


def test_a_proxy_that_is_not_trusted_is_noticed() -> None:
    proxy_check.forget()

    def scope(client: str, forwarded: str | None) -> dict[str, Any]:
        headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
        return {"type": "http", "client": (client, 1), "headers": headers}

    proxy_check.note(scope("203.0.113.9", None))
    proxy_check.note(scope("203.0.113.9", "203.0.113.9"))  # believed: the address is the learner's
    proxy_check.note(scope("93.184.216.34", "203.0.113.9"))  # a public peer: not this server's proxy
    assert proxy_check.warning() is None
    proxy_check.note(scope("172.18.0.1", "203.0.113.9"))
    assert proxy_check.warning() == {"address": "172.18.0.1"}
    proxy_check.forget()


def test_the_server_view_carries_the_proxy_warning(owner_api: Api) -> None:
    proxy_check.forget()
    assert owner_api.get("/server").json()["proxy_warning"] is None
    owner_api.client.get("/api/v1/health", headers={"X-Forwarded-For": "203.0.113.9"})  # testclient is no IP
    proxy_check.note({"type": "http", "client": ("10.0.0.2", 1), "headers": [(b"x-forwarded-for", b"203.0.113.9")]})
    assert owner_api.get("/server").json()["proxy_warning"] == {"address": "10.0.0.2"}
    proxy_check.forget()


def test_the_operators_phone_hears_of_an_unknown_app_once_per_host(
    owner_api: Api, app_side: TestClient, remote: Any, phone: Phone, frozen: Any
) -> None:
    assert owner_api.put("/server/alerts", {"url": TOPIC}).status_code == 200
    sign_in(owner_api, app_side)  # Claude: known, nothing sent
    assert phone == []
    sign_in(owner_api, app_side, OTHER, "Study Helper")
    assert len(phone) == 1
    body = phone[0]["body"]
    assert "Study Helper" in body and "studyhelper.example.org" in body and "owner" not in body
    frozen.advance(hours=2)
    sign_in(owner_api, app_side, OTHER, "Study Helper")  # the same host: once is enough
    assert len(phone) == 1
    sign_in(owner_api, app_side, "https://c1aude-login.example.net/cb", "Claude")  # a look-alike: told at once
    assert len(phone) == 2 and "c1aude-login.example.net" in phone[1]["body"]
