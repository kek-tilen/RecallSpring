"""Assistants sign in to RecallSpring (OAuth, ADR-016 §9, 2026-12-07): metadata, the sign-in request and page,
codes with PKCE, rotating refresh tokens, which apps may sign in (Cloud: known return addresses and this computer),
client ID metadata documents, ending sign-ins, and housekeeping."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from recallspring_api import connector_auth
from recallspring_api.api import oauth as oauth_api
from recallspring_api.db import get_engine, new_session
from recallspring_api.main import create_app
from recallspring_api.models import OAuthClient, OAuthGrant
from recallspring_api.services import assistant_ranges, oauth

from .conftest import PASSWORD, Api, FrozenClock, alembic_config, make_user

SERVER = "https://study.example.org"
RESOURCE = f"{SERVER}/mcp"
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
META_URL = "https://claude.ai/oauth/test-client-metadata"


@pytest.fixture
def remote(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setattr(settings, "remote_url", SERVER)
    oauth_api.reset_limits()
    connector_auth.forget_refused()
    yield settings
    oauth_api.reset_limits()
    connector_auth.forget_refused()


@pytest.fixture
def app_side() -> Iterator[TestClient]:
    """The assistant's side: no session cookie."""
    with TestClient(create_app()) as c:
        yield c


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def register(c: TestClient, redirect: str = CLAUDE_CALLBACK, name: str = "Claude") -> Any:
    return c.post("/oauth/register", json={"redirect_uris": [redirect], "client_name": name})


def authorize(c: TestClient, client_id: str, challenge: str, redirect: str = CLAUDE_CALLBACK, **extra: str) -> Any:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-1",
        "resource": RESOURCE,
        "scope": "connector",
        **extra,
    }
    return c.get("/oauth/authorize", params={k: v for k, v in params.items() if v != ""}, follow_redirects=False)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def request_id(response: Any) -> str:
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert location.startswith("/oauth/consent?"), location
    return query(location)["request"]


def allow(api: Api, rid: str) -> dict[str, str]:
    r = api.post("/oauth/request/allow", {"request": rid})
    assert r.status_code == 200, r.text
    return query(r.json()["redirect_to"])


def exchange(c: TestClient, client_id: str, code: str, verifier: str, redirect: str = CLAUDE_CALLBACK) -> Any:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_verifier": verifier,
        "resource": RESOURCE,
    }
    return c.post("/oauth/token", data=form)


def refresh(c: TestClient, client_id: str, token: str) -> Any:
    return c.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id})


def hello(c: TestClient, access: str) -> Any:
    return c.get("/api/v1/connector/hello", headers={"Authorization": f"Bearer {access}"})


def sign_in(api: Api, c: TestClient, redirect: str = CLAUDE_CALLBACK, name: str = "Claude") -> dict[str, Any]:
    client_id = register(c, redirect, name).json()["client_id"]
    verifier, challenge = pkce()
    back = allow(api, request_id(authorize(c, client_id, challenge, redirect)))
    r = exchange(c, client_id, back["code"], verifier, redirect)
    assert r.status_code == 200, r.text
    return {"client_id": client_id, **r.json(), "code": back["code"], "verifier": verifier}


# ---------------------------------------------------------------- metadata


def test_metadata_only_when_the_server_has_an_address(app_side: TestClient, settings: Any) -> None:
    assert settings.remote_url is None
    for path in (
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
    ):
        r = app_side.get(path)
        assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")
    assert app_side.get("/oauth/authorize").status_code == 404


def test_metadata_describes_the_server(app_side: TestClient, remote: Any) -> None:
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        prm = app_side.get(path).json()
        assert prm["resource"] == RESOURCE and prm["authorization_servers"] == [SERVER]
    meta = app_side.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"] == SERVER and meta["token_endpoint"] == f"{SERVER}/oauth/token"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["client_id_metadata_document_supported"] is True
    assert meta["token_endpoint_auth_methods_supported"] == ["none"]
    assert "offline_access" not in meta["scopes_supported"]


# ---------------------------------------------------------------- the whole sign-in


def test_claude_signs_in_and_uses_the_connector(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    reg = register(app_side)
    assert reg.status_code == 201 and reg.json()["token_endpoint_auth_method"] == "none"
    assert "client_secret" not in reg.json()
    client_id = reg.json()["client_id"]
    verifier, challenge = pkce()
    rid = request_id(authorize(app_side, client_id, challenge))
    view = owner_api.post("/oauth/request", {"request": rid}).json()
    shown = (view["name"], view["assistant"], view["known"], view["return_host"])
    assert shown == ("Claude", "claude", True, "claude.ai")
    assert view["username"] == "owner"
    # the request id is not a session: the app's own browser-less client cannot answer for the learner
    assert app_side.post("/api/v1/oauth/request/allow", json={"request": rid}).status_code in (401, 403)
    back = allow(owner_api, rid)
    assert back["state"] == "st-1" and back["iss"] == SERVER and back["code"].startswith("rsa_")
    assert owner_api.post("/oauth/request/allow", {"request": rid}).json()["code"] == "sign_in_request_gone"

    r = exchange(app_side, client_id, back["code"], verifier)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    tokens = r.json()
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600 and tokens["scope"] == "connector"
    assert tokens["access_token"].startswith("rso_") and tokens["refresh_token"].startswith("rsr_")
    h = hello(app_side, tokens["access_token"])
    assert h.status_code == 200 and h.json()["client"] == "claude" and 3590 <= h.json()["expires_in"] <= 3600

    settings_view = owner_api.get("/settings/connector").json()
    assert settings_view["sign_in_offered"] is True
    [signed] = settings_view["sign_ins"]
    assert (signed["assistant"], signed["name"], signed["return_host"]) == ("claude", "Claude", "claude.ai")
    assert signed["last_used_at"] is not None
    status = {i["key"]: i for i in owner_api.get("/settings/assistants").json()["items"]}
    assert status["claude"]["connected"] is True and status["claude"]["sign_ins"] == 1

    with new_session() as db:  # only hashes are kept
        dump = json.dumps([list(r) for r in db.execute(text("SELECT * FROM oauth_tokens")).all()], default=str)
        dump += json.dumps([list(r) for r in db.execute(text("SELECT * FROM oauth_requests")).all()], default=str)
    for secret in (tokens["access_token"], tokens["refresh_token"], back["code"], rid):
        assert secret not in dump


def test_a_code_works_once_and_its_reuse_ends_the_sign_in(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    s = sign_in(owner_api, app_side)
    again = exchange(app_side, s["client_id"], s["code"], s["verifier"])
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"
    assert hello(app_side, s["access_token"]).status_code == 401  # the sign-in it made ended
    assert owner_api.get("/settings/connector").json()["sign_ins"] == []


def test_pkce_is_required_and_checked(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    client_id = register(app_side).json()["client_id"]
    verifier, challenge = pkce()
    for extra in ({"code_challenge_method": "plain"}, {"code_challenge": ""}):
        r = authorize(app_side, client_id, challenge, **extra)
        assert r.status_code == 302 and r.headers["location"].startswith(CLAUDE_CALLBACK)
        assert query(r.headers["location"]) == {
            "error": "invalid_request",
            "error_description": "PKCE with code_challenge_method=S256 is required.",
            "state": "st-1",
            "iss": SERVER,
        }
    back = allow(owner_api, request_id(authorize(app_side, client_id, challenge)))
    wrong = exchange(app_side, client_id, back["code"], pkce()[0])
    assert wrong.status_code == 400 and wrong.json()["error"] == "invalid_grant"


def test_scope_and_resource_must_be_this_servers(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    client_id = register(app_side).json()["client_id"]
    _, challenge = pkce()
    r = authorize(app_side, client_id, challenge, scope="admin")
    assert query(r.headers["location"])["error"] == "invalid_scope"
    r = authorize(app_side, client_id, challenge, resource="https://other.example/mcp")
    assert query(r.headers["location"])["error"] == "invalid_target"
    assert request_id(authorize(app_side, client_id, challenge, scope="connector offline_access"))
    assert request_id(authorize(app_side, client_id, challenge, resource="", scope=""))  # both may be left out


def test_cancel_goes_back_with_access_denied(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    client_id = register(app_side).json()["client_id"]
    rid = request_id(authorize(app_side, client_id, pkce()[1]))
    r = owner_api.post("/oauth/request/deny", {"request": rid})
    assert query(r.json()["redirect_to"])["error"] == "access_denied"


def test_the_learner_is_never_sent_to_an_unchecked_address(app_side: TestClient, remote: Any) -> None:
    client_id = register(app_side).json()["client_id"]
    r = authorize(app_side, client_id, pkce()[1], redirect="https://claude.ai/somewhere-else")
    assert r.status_code == 302 and r.headers["location"] == "/oauth/consent?problem=redirect_uri"
    r = authorize(app_side, "rsoc_unknown", pkce()[1])
    assert r.headers["location"] == "/oauth/consent?problem=unknown_app"


# ---------------------------------------------------------------- refresh tokens


def test_refresh_tokens_rotate_and_a_reused_one_ends_the_sign_in(
    owner_api: Api, app_side: TestClient, remote: Any, frozen: FrozenClock
) -> None:
    s = sign_in(owner_api, app_side)
    r = refresh(app_side, s["client_id"], s["refresh_token"])
    assert r.status_code == 200, r.text
    fresh = r.json()
    assert fresh["refresh_token"] != s["refresh_token"] and hello(app_side, fresh["access_token"]).status_code == 200
    assert refresh(app_side, "rsoc_someone-else", fresh["refresh_token"]).json()["error"] == "invalid_grant"
    # Within seconds the old one again is an app that retried or refreshed twice at once: refused, nothing ends
    retry = refresh(app_side, s["client_id"], s["refresh_token"])
    assert retry.status_code == 400 and retry.json()["error"] == "invalid_grant"
    assert hello(app_side, fresh["access_token"]).status_code == 200
    frozen.advance(seconds=31)  # later it may be a copy: the sign-in ends
    stolen = refresh(app_side, s["client_id"], s["refresh_token"])
    assert stolen.status_code == 400 and stolen.json()["error"] == "invalid_grant"
    assert hello(app_side, fresh["access_token"]).status_code == 401
    assert refresh(app_side, s["client_id"], fresh["refresh_token"]).json()["error"] == "invalid_grant"
    assert "may have been copied" in json.dumps(owner_api.get("/history").json())


def test_an_access_token_ends_after_an_hour(
    owner_api: Api, app_side: TestClient, remote: Any, frozen: FrozenClock
) -> None:
    s = sign_in(owner_api, app_side)
    frozen.advance(minutes=59)
    assert hello(app_side, s["access_token"]).status_code == 200
    frozen.advance(minutes=2)
    assert hello(app_side, s["access_token"]).status_code == 401
    assert refresh(app_side, s["client_id"], s["refresh_token"]).status_code == 200


def test_tokens_are_for_this_servers_address_only(
    owner_api: Api, app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = sign_in(owner_api, app_side)
    monkeypatch.setattr(remote, "remote_url", "https://moved.example.org")
    connector_auth.forget_refused()
    assert hello(app_side, s["access_token"]).status_code == 401
    assert refresh(app_side, s["client_id"], s["refresh_token"]).status_code == 400
    assert owner_api.get("/settings/connector").json()["sign_ins"] == []  # no longer listed as connected
    status = {i["key"]: i for i in owner_api.get("/settings/assistants").json()["items"]}
    assert status["claude"]["connected"] is False
    with new_session() as db:  # and the nightly tidy ends it, with the reason in History
        assert oauth.tidy(db)["ended"] == 1
        db.commit()
    assert "the server's address changed" in json.dumps(owner_api.get("/history").json())


# ---------------------------------------------------------------- which apps may sign in


def test_on_cloud_only_known_assistants_and_this_computer(
    owner_api: Api, app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote, "deployment", "cloud")
    r = register(app_side, "https://studybuddy.example.net/cb", "Study Buddy")
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    for ok in (CLAUDE_CALLBACK, "https://claude.com/api/mcp/auth_callback", "http://127.0.0.1/callback"):
        assert register(app_side, ok).status_code == 201
    for bad in (
        "http://claude.ai/cb",
        "https://claude.ai/cb#x",
        "ftp://127.0.0.1/cb",
        "javascript:alert(1)",
        "https://claude.ai/any/path",  # only the documented callbacks (review 2026-12-07, O10)
        "https://claude.ai:8443/api/mcp/auth_callback",
        "https://chatgpt.com/connector/oauth/a/b",
    ):
        assert register(app_side, bad).status_code == 400, bad
    for ok in ("https://chatgpt.com/connector_platform_oauth_redirect", "https://chatgpt.com/connector/oauth/abc_1"):
        assert register(app_side, ok).status_code == 201


def test_self_hosted_accepts_another_app_and_says_it_does_not_know_it(
    owner_api: Api, app_side: TestClient, remote: Any
) -> None:
    redirect = "https://studybuddy.example.net/cb"
    client_id = register(app_side, redirect, "Study Buddy").json()["client_id"]
    rid = request_id(authorize(app_side, client_id, pkce()[1], redirect))
    view = owner_api.post("/oauth/request", {"request": rid}).json()
    assert (view["name"], view["known"], view["return_host"]) == ("Study Buddy", False, "studybuddy.example.net")


def test_an_app_on_this_computer_may_use_another_port(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    s = sign_in(owner_api, app_side, "http://127.0.0.1:1455/callback", "Codex CLI")
    assert hello(app_side, s["access_token"]).json()["client"] == "codex"  # the name picks the label of its grades
    client_id = register(app_side, "http://127.0.0.1/callback", "Codex").json()["client_id"]
    rid = request_id(authorize(app_side, client_id, pkce()[1], "http://127.0.0.1:53111/callback"))
    view = owner_api.post("/oauth/request", {"request": rid}).json()
    # ...but never makes it known: anyone can register an app called Codex (review 2026-12-07, O2)
    assert (view["name"], view["known"], view["on_this_computer"], view["return_host"]) == ("Codex", False, True, "")
    r = authorize(app_side, client_id, pkce()[1], "http://localhost:53111/callback")  # another host: refused
    assert r.headers["location"] == "/oauth/consent?problem=redirect_uri"


# ---------------------------------------------------------------- client ID metadata documents


class Documents:
    def __init__(self) -> None:
        self.docs: dict[str, Any] = {}
        self.fetched: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.fetched.append(url)
        if url not in self.docs:
            return httpx.Response(404)
        return httpx.Response(200, json=self.docs[url])


@pytest.fixture
def documents(monkeypatch: pytest.MonkeyPatch) -> Documents:
    docs = Documents()
    monkeypatch.setattr(oauth, "TRANSPORT", httpx.MockTransport(docs))
    return docs


def test_an_app_known_by_its_metadata_address(
    owner_api: Api, app_side: TestClient, remote: Any, documents: Documents, frozen: FrozenClock
) -> None:
    documents.docs[META_URL] = {"client_id": META_URL, "client_name": "Claude", "redirect_uris": [CLAUDE_CALLBACK]}
    verifier, challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, META_URL, challenge)))
    r = exchange(app_side, META_URL, back["code"], verifier)
    assert r.status_code == 200 and hello(app_side, r.json()["access_token"]).json()["client"] == "claude"
    request_id(authorize(app_side, META_URL, challenge))
    assert documents.fetched == [META_URL]  # read once a day
    frozen.advance(hours=25)
    request_id(authorize(app_side, META_URL, challenge))
    assert documents.fetched == [META_URL, META_URL]


def test_the_chatgpt_app_signs_in_as_codex_and_counts_for_chatgpt(
    owner_api: Api, app_side: TestClient, remote: Any, documents: Documents
) -> None:
    """2026-12-10: the ChatGPT app on a computer includes Codex and signs in with OpenAI's Codex document."""
    loopback = "http://127.0.0.1:44445/callback"
    documents.docs[oauth.OPENAI_CODEX_CLIENT] = {
        "client_id": oauth.OPENAI_CODEX_CLIENT,
        "client_name": "Codex",
        "redirect_uris": ["http://127.0.0.1/callback", "http://localhost/callback"],
    }
    verifier, challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, oauth.OPENAI_CODEX_CLIENT, challenge, loopback)))
    assert exchange(app_side, oauth.OPENAI_CODEX_CLIENT, back["code"], verifier, loopback).status_code == 200
    [g] = owner_api.get("/settings/connector").json()["sign_ins"]
    assert g["assistant"] == "codex" and g["openai_app"] is True and g["verified"] is False
    status = {i["key"]: i for i in owner_api.get("/settings/assistants").json()["items"]}
    assert status["codex"]["connected"] is True and status["chatgpt"]["connected"] is True
    assert status["chatgpt"]["sign_ins"] == 1


def test_another_app_calling_itself_codex_does_not_count_for_chatgpt(
    owner_api: Api, app_side: TestClient, remote: Any
) -> None:
    sign_in(owner_api, app_side, "http://127.0.0.1:5000/callback", "Codex")
    [g] = owner_api.get("/settings/connector").json()["sign_ins"]
    assert g["assistant"] == "codex" and g["openai_app"] is False
    status = {i["key"]: i for i in owner_api.get("/settings/assistants").json()["items"]}
    assert status["codex"]["connected"] is True and status["chatgpt"]["connected"] is False


@pytest.mark.parametrize(
    ("client_id", "doc", "problem"),
    [
        (META_URL, {"client_id": "https://claude.ai/other", "redirect_uris": [CLAUDE_CALLBACK]}, "metadata_mismatch"),
        (META_URL, {"client_id": META_URL, "redirect_uris": ["http://evil.example/cb"]}, "metadata_redirects"),
        (META_URL, None, "metadata_unavailable"),
        ("https://intranet.corp.example/meta", None, "metadata_address"),
        ("https://93.184.216.34/meta", None, "metadata_address"),
        ("https://claude.ai/", None, "metadata_address"),
    ],
)
def test_a_bad_metadata_document_shows_the_page(
    app_side: TestClient, remote: Any, documents: Documents, client_id: str, doc: Any, problem: str
) -> None:
    if doc is not None:
        documents.docs[client_id] = doc
    r = authorize(app_side, client_id, pkce()[1])
    assert r.headers["location"] == f"/oauth/consent?problem={problem}"
    if problem == "metadata_address":
        assert documents.fetched == []  # never fetched


# ---------------------------------------------------------------- ending sign-ins


def test_disconnect_and_a_new_password_end_sign_ins(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    one = sign_in(owner_api, app_side)
    grant = owner_api.get("/settings/connector").json()["sign_ins"][0]["id"]
    r = owner_api.post(f"/settings/connector/sign-ins/{grant}/end")
    assert r.status_code == 200 and r.json()["ended"] is True
    assert hello(app_side, one["access_token"]).status_code == 401

    two = sign_in(owner_api, app_side)
    assert owner_api.post("/settings/connector/clients/claude/disconnect").json()["sign_ins_ended"] == 1
    assert hello(app_side, two["access_token"]).status_code == 401

    three = sign_in(owner_api, app_side)
    token = owner_api.post("/settings/connector/tokens", {"client": "codex"}).json()["token"]
    r = owner_api.post("/auth/password", {"current_password": PASSWORD, "new_password": "x" * 16})
    assert r.status_code == 200, r.text
    assert hello(app_side, three["access_token"]).status_code == 401
    assert hello(app_side, token).status_code == 200  # connector tokens stay
    events = json.dumps(owner_api.get("/history").json())
    assert "Assistant signed in" in events and "your password changed" in events


def test_another_learner_cannot_end_my_sign_in(
    owner_api: Api, app_side: TestClient, remote: Any, client: TestClient
) -> None:
    sign_in(owner_api, app_side)
    grant = owner_api.get("/settings/connector").json()["sign_ins"][0]["id"]
    make_user("other")
    with TestClient(create_app()) as c:
        other = Api(c)
        assert other.login("other").status_code == 200
        assert other.post(f"/settings/connector/sign-ins/{grant}/end").status_code == 404
        assert other.get("/settings/connector").json()["sign_ins"] == []


# ---------------------------------------------------------------- housekeeping and the migration


def test_tidy_ends_unused_sign_ins_and_removes_unused_registrations(
    owner_api: Api, app_side: TestClient, remote: Any, frozen: FrozenClock
) -> None:
    sign_in(owner_api, app_side)
    register(app_side, name="Never used")
    frozen.advance(days=31)
    with new_session() as db:
        done = oauth.tidy(db)
        db.commit()
    assert done["ended"] == 1 and done["clients"] == 1
    with new_session() as db:
        assert db.scalar(select(OAuthGrant.end_reason)) == "unused"
        assert [c.client_name for c in db.scalars(select(OAuthClient))] == ["Claude"]


def test_migration_0071_round_trip(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    sign_in(owner_api, app_side)
    get_engine().dispose()
    cfg = alembic_config(os.environ["RS_DATABASE_URL"])
    try:
        command.downgrade(cfg, "0070")
        with get_engine().connect() as conn:
            assert conn.scalar(text("SELECT to_regclass('oauth_grants')")) is None
        get_engine().dispose()
    finally:
        command.upgrade(cfg, "head")
    with new_session() as db:
        assert db.scalar(select(OAuthGrant)) is None  # downgrade ended every sign-in; tokens and records stay


# ---------------------------------------------------------------- after the independent review (2026-12-07)


class Slow(httpx.SyncByteStream):
    def __init__(self, parts: list[bytes], pause: float) -> None:
        self.parts, self.pause = parts, pause

    def __iter__(self) -> Iterator[bytes]:
        import time

        for part in self.parts:
            time.sleep(self.pause)
            yield part


def test_a_slow_or_compressed_metadata_document_is_cut_off(
    app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O1: the whole read has a deadline (not only each read), and a compressed body is never inflated."""
    body = json.dumps({"client_id": META_URL, "redirect_uris": [CLAUDE_CALLBACK]}).encode()
    seen: list[str] = []

    def slow(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, stream=Slow([body[:10], body[10:20], body[20:]], 0.2))

    monkeypatch.setattr(oauth, "METADATA_SECONDS", 0.3)
    monkeypatch.setattr(oauth, "TRANSPORT", httpx.MockTransport(slow))
    r = authorize(app_side, META_URL, pkce()[1])
    assert r.headers["location"] == "/oauth/consent?problem=metadata_unavailable"
    r = authorize(app_side, META_URL, pkce()[1])  # remembered for a minute: not read again
    assert r.headers["location"] == "/oauth/consent?problem=metadata_unavailable" and len(seen) == 1

    oauth.reset_memory()
    gz = httpx.MockTransport(lambda _: httpx.Response(200, content=b"\x1f\x8b", headers={"Content-Encoding": "gzip"}))
    monkeypatch.setattr(oauth, "TRANSPORT", gz)
    assert authorize(app_side, META_URL, pkce()[1]).headers["location"].endswith("problem=metadata_unavailable")

    oauth.reset_memory()
    monkeypatch.setattr(oauth, "_fetching", __import__("threading").BoundedSemaphore(1))
    oauth._fetching.acquire()  # every reading slot taken
    assert authorize(app_side, META_URL, pkce()[1]).headers["location"] == "/oauth/consent?problem=busy"


def test_an_app_never_becomes_known_by_its_name(
    owner_api: Api, app_side: TestClient, remote: Any, documents: Documents
) -> None:
    """O2: only Claude Code's published metadata address makes an app on this computer known."""
    client_id = register(app_side, "http://localhost:3118/callback", "Claude Code").json()["client_id"]
    rid = request_id(authorize(app_side, client_id, pkce()[1], "http://localhost:3118/callback"))
    view = owner_api.post("/oauth/request", {"request": rid}).json()
    assert (view["name"], view["known"], view["on_this_computer"]) == ("Claude Code", False, True)
    documents.docs[oauth.CLAUDE_CODE_CLIENT] = {
        "client_id": oauth.CLAUDE_CODE_CLIENT,
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback"],
    }
    rid = request_id(authorize(app_side, oauth.CLAUDE_CODE_CLIENT, pkce()[1], "http://localhost:4711/callback"))
    view = owner_api.post("/oauth/request", {"request": rid}).json()
    assert (view["name"], view["known"], view["on_this_computer"]) == ("Claude", True, True)


def test_a_registration_an_app_still_holds_is_kept(
    owner_api: Api, app_side: TestClient, remote: Any, frozen: FrozenClock
) -> None:
    """O4: an unfinished sign-in, or one disconnected long ago, does not make the app's client_id unknown."""
    client_id = register(app_side).json()["client_id"]
    request_id(authorize(app_side, client_id, pkce()[1]))  # the learner closed the page
    frozen.advance(hours=25)
    with new_session() as db:
        oauth.tidy(db)
        db.commit()
    s_verifier, s_challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, client_id, s_challenge)))  # the next evening: works
    assert exchange(app_side, client_id, back["code"], s_verifier).status_code == 200
    grant = owner_api.get("/settings/connector").json()["sign_ins"][0]["id"]
    owner_api.post(f"/settings/connector/sign-ins/{grant}/end")
    frozen.advance(days=62)
    with new_session() as db:
        done = oauth.tidy(db)
        db.commit()
    assert done["grants"] == 1 and done["clients"] == 0
    assert request_id(authorize(app_side, client_id, pkce()[1]))  # after the holidays: still known
    frozen.advance(days=366)
    with new_session() as db:
        assert oauth.tidy(db)["clients"] == 1  # a year unused: gone


def test_unchecked_input_is_a_400_not_a_server_error(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    """O5."""
    r = app_side.post("/oauth/register", json={"redirect_uris": [CLAUDE_CALLBACK], "client_name": "Bad\x00name"})
    assert r.status_code == 201 and r.json()["client_name"] == "Bad name"
    r = app_side.post("/oauth/register", json={"redirect_uris": [CLAUDE_CALLBACK], "grant_types": [{}]})
    assert r.status_code == 400 and r.json()["error"] == "invalid_client_metadata"
    r = app_side.post(
        "/oauth/register", content=b"[" * 5000 + b"]" * 5000, headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 400
    r = app_side.post("/oauth/register", json={"redirect_uris": ["https://claude.ai/api/mcp/auth_callback\x00"]})
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    client_id = register(app_side).json()["client_id"]
    r = authorize(app_side, client_id, pkce()[1], state="a\x00b")
    assert r.status_code == 302 and "state" not in query(r.headers["location"])
    assert query(r.headers["location"])["error"] == "invalid_request"
    assert authorize(app_side, "rsoc_\x00", pkce()[1]).headers["location"] == "/oauth/consent?problem=unknown_app"


def test_errors_go_back_on_their_own_only_to_known_addresses(app_side: TestClient, remote: Any) -> None:
    """O6: a link on this server never sends a browser to an address anyone registered."""
    redirect = "https://example.com/cb"
    client_id = register(app_side, redirect, "Probe").json()["client_id"]
    r = authorize(app_side, client_id, pkce()[1], redirect, response_type="token")
    assert r.headers["location"] == "/oauth/consent?problem=unsupported_response_type"
    r = authorize(app_side, client_id, pkce()[1], redirect, scope="admin")
    assert r.headers["location"] == "/oauth/consent?problem=invalid_scope"


def test_a_code_allowed_before_a_disconnect_makes_no_sign_in(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    """O7."""
    client_id = register(app_side).json()["client_id"]
    verifier, challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, client_id, challenge)))
    assert owner_api.post("/settings/connector/clients/claude/disconnect").status_code == 200
    assert exchange(app_side, client_id, back["code"], verifier).json()["error"] == "invalid_grant"
    verifier, challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, client_id, challenge)))
    assert owner_api.post("/auth/password", {"current_password": PASSWORD, "new_password": "y" * 16}).status_code == 200
    assert exchange(app_side, client_id, back["code"], verifier).json()["error"] == "invalid_grant"
    assert owner_api.get("/settings/connector").json()["sign_ins"] == []


def test_metadata_apps_that_never_started_a_sign_in_go(
    app_side: TestClient, remote: Any, documents: Documents, frozen: FrozenClock
) -> None:
    """O9."""
    documents.docs[META_URL] = {"client_id": META_URL, "redirect_uris": [CLAUDE_CALLBACK]}
    r = authorize(app_side, META_URL, pkce()[1], "https://claude.com/api/mcp/auth_callback")  # not its address
    assert r.headers["location"] == "/oauth/consent?problem=redirect_uri"
    frozen.advance(hours=25)
    with new_session() as db:
        assert oauth.tidy(db)["clients"] == 1


def test_return_addresses_with_odd_hosts_are_refused(app_side: TestClient, remote: Any) -> None:
    """O10 (self-hosted)."""
    for bad in (
        "https://evil.example\\.claude.ai/cb",
        "https://evil.example:8443/cb",
        "https://ex ample.com/cb",
        "https://exa_mple.com/cb",
    ):
        assert register(app_side, bad).status_code == 400, bad
    client_id = register(app_side, "https://claude.ai/any/path", "Evil").json()["client_id"]
    rid = request_id(authorize(app_side, client_id, pkce()[1], "https://claude.ai/any/path"))
    assert rid  # accepted on a server of one's own, but shown as an unknown app (below)


def test_any_path_on_a_known_host_is_not_claude(owner_api: Api, app_side: TestClient, remote: Any) -> None:
    client_id = register(app_side, "https://claude.ai/any/path", "Evil").json()["client_id"]
    rid = request_id(authorize(app_side, client_id, pkce()[1], "https://claude.ai/any/path"))
    view = owner_api.post("/oauth/request", {"request": rid}).json()
    assert (view["name"], view["known"], view["assistant"]) == ("Evil", False, "other")


def test_endpoint_details_follow_the_specifications(
    owner_api: Api, app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O12: parameters sent twice, a chunked token request, 429 with Retry-After."""
    client_id = register(app_side).json()["client_id"]
    base = f"/oauth/authorize?response_type=code&client_id={client_id}&code_challenge={pkce()[1]}"
    base += f"&code_challenge_method=S256&redirect_uri={CLAUDE_CALLBACK}"
    r = app_side.get(base + "&scope=admin&scope=connector", follow_redirects=False)
    assert query(r.headers["location"])["error"] == "invalid_request"
    r = app_side.get(base + f"&client_id={client_id}", follow_redirects=False)
    assert r.headers["location"] == "/oauth/consent?problem=invalid_request"
    r = app_side.post(
        "/oauth/token",
        content=b"grant_type=refresh_token&grant_type=authorization_code",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 400 and r.json()["error"] == "invalid_request"

    def chunks() -> Iterator[bytes]:
        yield b"grant_type=refresh_token&refresh_token=rsr_x&client_id=x"

    r = app_side.post("/oauth/token", content=chunks(), headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"  # not "Sign in first."
    monkeypatch.setitem(oauth_api._LIMITS, "token", (1, 60))
    oauth_api.reset_limits()
    refresh(app_side, client_id, "rsr_x")
    r = refresh(app_side, client_id, "rsr_x")
    assert r.status_code == 429 and r.headers["retry-after"] == "60"
    assert r.json()["error"] == "temporarily_unavailable"


def test_an_app_can_sign_out_and_signing_in_again_replaces_its_sign_in(
    owner_api: Api, app_side: TestClient, remote: Any
) -> None:
    """OG5: /oauth/revoke, and the same app signing in again for the same learner."""
    s = sign_in(owner_api, app_side)
    assert app_side.post("/oauth/revoke", data={"token": "rsr_unknown", "client_id": s["client_id"]}).status_code == 200
    r = app_side.post("/oauth/revoke", data={"token": s["refresh_token"], "client_id": "rsoc_someone-else"})
    assert r.status_code == 200 and hello(app_side, s["access_token"]).status_code == 200  # not its sign-in
    r = app_side.post("/oauth/revoke", data={"token": s["refresh_token"], "client_id": s["client_id"]})
    assert r.status_code == 200 and hello(app_side, s["access_token"]).status_code == 401
    assert "the assistant signed out" in json.dumps(owner_api.get("/history").json())
    assert (
        app_side.get("/.well-known/oauth-authorization-server").json()["revocation_endpoint"]
        == f"{SERVER}/oauth/revoke"
    )

    first_verifier, first_challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, s["client_id"], first_challenge)))
    first = exchange(app_side, s["client_id"], back["code"], first_verifier).json()
    verifier, challenge = pkce()
    back = allow(owner_api, request_id(authorize(app_side, s["client_id"], challenge)))
    second = exchange(app_side, s["client_id"], back["code"], verifier).json()
    assert hello(app_side, first["access_token"]).status_code == 401
    assert hello(app_side, second["access_token"]).status_code == 200
    assert len(owner_api.get("/settings/connector").json()["sign_ins"]) == 1


def test_sign_in_is_offered_only_on_https_or_this_computer(
    owner_api: Api, app_side: TestClient, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OG7: codes and tokens never travel unencrypted over a network."""
    monkeypatch.setattr(settings, "remote_url", "http://192.168.1.20:4318")
    assert app_side.get("/.well-known/oauth-authorization-server").status_code == 404
    assert owner_api.get("/settings/connector").json()["sign_in_offered"] is False
    monkeypatch.setattr(settings, "remote_url", "http://demo.localhost:4328")
    assert app_side.get("/.well-known/oauth-authorization-server").status_code == 200


def test_ipv6_callers_count_by_their_64(remote: Any) -> None:
    """OG3: one connection's IPv6 addresses share one counter."""
    from starlette.requests import Request

    def req(host: str) -> Request:
        return Request({"type": "http", "client": (host, 1), "headers": []})

    assert oauth_api.caller(req("2001:db8:1:2::5")) == oauth_api.caller(req("2001:db8:1:2:ffff::9"))
    assert oauth_api.caller(req("2001:db8:1:3::5")) != oauth_api.caller(req("2001:db8:1:2::5"))
    assert oauth_api.caller(req("::ffff:203.0.113.7")) == "203.0.113.7"
    assert oauth_api.caller(req("203.0.113.7")) == "203.0.113.7"


# ---------------------------------------------------------------- after the re-check (2026-12-08)


def at(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """The next requests come from ``address`` (the limits and the refresh grace compare callers)."""
    monkeypatch.setattr(oauth_api, "caller", lambda _request: address)


def test_one_caller_cannot_hold_every_open_sign_in_request(
    owner_api: Api, app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1: each caller has its own share of open requests; at the server-wide ceiling the oldest expire."""
    client_id = register(app_side).json()["client_id"]
    monkeypatch.setitem(oauth_api._LIMITS, "authorize_open", (3, 600))
    oauth_api.reset_limits()
    at(monkeypatch, "203.0.113.5")
    held = [request_id(authorize(app_side, client_id, pkce()[1])) for _ in range(3)]
    assert authorize(app_side, client_id, pkce()[1]).headers["location"] == "/oauth/consent?problem=busy"
    monkeypatch.setattr(oauth, "MAX_OPEN_REQUESTS", 3)
    at(monkeypatch, "198.51.100.9")  # a learner elsewhere still gets through: the oldest request expires
    mine = request_id(authorize(app_side, client_id, pkce()[1]))
    assert owner_api.post("/oauth/request", {"request": held[0]}).status_code == 410
    assert owner_api.post("/oauth/request", {"request": held[1]}).status_code == 200
    assert owner_api.post("/oauth/request", {"request": mine}).status_code == 200


def test_only_registrations_that_were_made_count(
    app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1: refused registrations fill nothing; each caller has a day's share; the server-wide day is a last resort."""
    monkeypatch.setitem(oauth_api._LIMITS, "register", (100, 3600))
    monkeypatch.setitem(oauth_api._LIMITS, "register_made", (1, 86_400))
    monkeypatch.setitem(oauth_api._LIMITS, "register_all", (2, 86_400))
    oauth_api.reset_limits()
    at(monkeypatch, "203.0.113.5")
    for _ in range(5):
        assert app_side.post("/oauth/register", json={"redirect_uris": ["ftp://x"]}).status_code == 400
    assert register(app_side).status_code == 201
    r = register(app_side)
    assert r.status_code == 429 and "from this address" in r.json()["error_description"]
    at(monkeypatch, "198.51.100.9")
    assert register(app_side).status_code == 201
    at(monkeypatch, "192.0.2.77")
    r = register(app_side)
    assert r.status_code == 429 and "no more registrations today" in r.json()["error_description"]


def test_a_metadata_server_that_trickles_its_headers_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2: the deadline covers the status line and headers too (a watchdog closes the client)."""
    import socket
    import threading
    import time

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    stop = threading.Event()

    def trickle() -> None:
        conn, _ = listener.accept()
        conn.recv(4096)
        try:
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            while not stop.is_set():
                conn.sendall(b"X")  # a header that never ends, a byte at a time
                time.sleep(0.2)
        except OSError:
            pass
        finally:
            conn.close()

    threading.Thread(target=trickle, daemon=True).start()
    monkeypatch.setattr(oauth, "TRANSPORT", None)
    monkeypatch.setattr(oauth, "METADATA_SECONDS", 1.0)
    monkeypatch.setattr(oauth, "METADATA_READ_SECONDS", 1.0)
    began = time.monotonic()
    try:
        with pytest.raises(oauth.PageError):
            oauth._read_metadata(f"http://127.0.0.1:{port}/meta")
        assert 0.9 < time.monotonic() - began < 3.0  # cut off by the deadline, not before
    finally:
        stop.set()
        listener.close()


def test_metadata_reads_are_shared_out_and_a_stored_document_still_serves(
    owner_api: Api, app_side: TestClient, remote: Any, documents: Documents, frozen: FrozenClock
) -> None:
    """R2: two reads per caller; when reading again fails or is busy, a document stored this week serves."""
    oauth.reset_memory()
    oauth._take_place("198.51.100.1")
    oauth._take_place("198.51.100.1")
    with pytest.raises(oauth.PageError):
        oauth._take_place("198.51.100.1")
    oauth._take_place("198.51.100.2")
    for who in ("198.51.100.1", "198.51.100.1", "198.51.100.2"):
        oauth._give_place(who)
    assert oauth._reading == {}

    documents.docs[META_URL] = {"client_id": META_URL, "client_name": "Claude", "redirect_uris": [CLAUDE_CALLBACK]}
    request_id(authorize(app_side, META_URL, pkce()[1]))
    frozen.advance(hours=25)
    del documents.docs[META_URL]  # its server answers 404 now
    request_id(authorize(app_side, META_URL, pkce()[1]))  # the stored document serves
    assert len(documents.fetched) == 2
    frozen.advance(days=7)
    r = authorize(app_side, META_URL, pkce()[1])
    assert r.headers["location"] == "/oauth/consent?problem=metadata_unavailable"


def test_a_sign_in_body_of_unknown_length_over_the_limit_is_a_413(app_side: TestClient, remote: Any) -> None:
    """R3: sign-in paths take any framing without a session, up to the anonymous size: a longer chunked body is
    a 413 with the limit in KB, never 500."""
    from recallspring_api import body_limit

    def chunks() -> Iterator[bytes]:
        for _ in range(10):
            yield b"a" * 16_384

    for path in ("/oauth/register", "/oauth/token", "/oauth/revoke"):
        r = app_side.post(path, content=chunks(), headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert r.status_code == 413, (path, r.status_code, r.text)
        assert r.json()["code"] == "body_too_large" and "64 KB" in r.json()["message"]
    assert (body_limit.size(65_536), body_limit.size(1024**2), body_limit.size(5 * 1024**2)) == (
        "64 KB",
        "1 MB",
        "5 MB",
    )


def test_text_that_cannot_be_stored_is_refused_or_replaced(app_side: TestClient, remote: Any) -> None:
    """R4: a lone surrogate from JSON: replaced in a name, refused in a return address; never 500 or 503."""
    head = {"Content-Type": "application/json"}
    body = b'{"redirect_uris": ["http://127.0.0.1/cb"], "client_name": "a\\ud800b"}'
    r = app_side.post("/oauth/register", content=body, headers=head)
    assert r.status_code == 201 and r.json()["client_name"] == "a?b"
    r = app_side.post("/oauth/register", content=b'{"redirect_uris": ["http://127.0.0.1/cb\\ud800"]}', headers=head)
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    assert oauth.bad_text("ok\ud800") and oauth.bad_text("a\x00") and not oauth.bad_text("Študij ✓")


def test_a_refresh_token_used_again_within_seconds(
    owner_api: Api, app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5: from the same address it is an app retrying (refused, recorded in History); from another address it may
    be a copy, and the sign-in ends."""
    at(monkeypatch, "203.0.113.5")
    s = sign_in(owner_api, app_side)
    fresh = refresh(app_side, s["client_id"], s["refresh_token"]).json()
    assert refresh(app_side, s["client_id"], s["refresh_token"]).status_code == 400
    assert hello(app_side, fresh["access_token"]).status_code == 200
    assert "used again within seconds from the same address" in json.dumps(owner_api.get("/history").json())

    at(monkeypatch, "203.0.113.5")
    t = sign_in(owner_api, app_side)
    newer = refresh(app_side, t["client_id"], t["refresh_token"]).json()
    at(monkeypatch, "198.51.100.66")  # the copy, seconds later from elsewhere
    assert refresh(app_side, t["client_id"], t["refresh_token"]).status_code == 400
    assert hello(app_side, newer["access_token"]).status_code == 401
    assert "came from two addresses within seconds" in json.dumps(owner_api.get("/history").json())


def test_claude_code_on_two_computers_keeps_both_sign_ins(
    owner_api: Api, app_side: TestClient, remote: Any, documents: Documents
) -> None:
    """R6: one published client_id on every computer: a new sign-in does not end the other computer's."""
    documents.docs[oauth.CLAUDE_CODE_CLIENT] = {
        "client_id": oauth.CLAUDE_CODE_CLIENT,
        "client_name": "Claude Code",
        "redirect_uris": ["http://localhost/callback"],
    }

    def on_computer(port: int) -> dict[str, Any]:
        verifier, challenge = pkce()
        redirect = f"http://localhost:{port}/callback"
        back = allow(owner_api, request_id(authorize(app_side, oauth.CLAUDE_CODE_CLIENT, challenge, redirect)))
        r = exchange(app_side, oauth.CLAUDE_CODE_CLIENT, back["code"], verifier, redirect)
        assert r.status_code == 200, r.text
        return r.json()

    laptop, desktop = on_computer(4711), on_computer(4712)
    assert hello(app_side, laptop["access_token"]).status_code == 200
    assert hello(app_side, desktop["access_token"]).status_code == 200
    rows = owner_api.get("/settings/connector").json()["sign_ins"]
    assert [(r["assistant"], r["verified"]) for r in rows] == [("claude", True), ("claude", True)]


def test_settings_and_history_say_when_an_app_only_named_itself(
    owner_api: Api, app_side: TestClient, remote: Any
) -> None:
    """R7: an app on this computer that calls itself Claude is not shown as Claude."""
    sign_in(owner_api, app_side, "http://127.0.0.1:5000/cb", "Claude")
    sign_in(owner_api, app_side)  # Claude at its documented callback
    rows = owner_api.get("/settings/connector").json()["sign_ins"]
    assert [(r["name"], r["return_host"], r["verified"]) for r in rows] == [
        ("Claude", "", False),
        ("Claude", "claude.ai", True),
    ]
    history = json.dumps(owner_api.get("/history").json())
    assert "An app calling itself Claude on your computer" in history and "Claude from claude.ai" in history


# ---------------------------------------------------------------- OG3: the assistants' own address ranges (2026-12-10)


def test_a_providers_published_range_counts_as_that_provider(remote: Any) -> None:
    """Claude's and ChatGPT's servers call from many addresses: inside a published range they are one caller."""
    from starlette.requests import Request

    def req(host: str) -> Request:
        return Request({"type": "http", "client": (host, 1), "headers": []})

    anthropic = assistant_ranges.ANTHROPIC[0].split("/")[0]
    assert oauth_api.caller(req(anthropic)) == "provider:anthropic"
    assert oauth_api.caller(req(f"::ffff:{anthropic}")) == "provider:anthropic"
    openai = assistant_ranges.OPENAI_SNAPSHOT[0].split("/")[0]
    assert oauth_api.caller(req(openai)) == "provider:openai"
    assert oauth_api.caller(req("203.0.113.7")) == "203.0.113.7"
    assert oauth_api.is_provider("provider:openai") and not oauth_api.is_provider("provider:openai:other")


def test_a_provider_registers_for_many_learners_but_only_with_its_own_callback(
    app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ordinary share of registrations a day would stop the 21st learner who connects Claude."""
    monkeypatch.setitem(oauth_api._LIMITS, "register_made", (1, 86_400))
    oauth_api.reset_limits()
    at(monkeypatch, "203.0.113.5")
    assert register(app_side).status_code == 201
    assert register(app_side).status_code == 429
    at(monkeypatch, "provider:anthropic")
    for _ in range(3):
        assert register(app_side).status_code == 201
    other = "https://elsewhere.example.org/callback"  # from Claude's range, but not Claude's callback
    assert register(app_side, other).status_code == 201
    assert register(app_side, other).status_code == 429
    chatgpt = "https://chatgpt.com/connector_platform_oauth_redirect"
    assert register(app_side, chatgpt).status_code == 429  # ChatGPT's callback is not Anthropic's own
    at(monkeypatch, "provider:openai")
    assert register(app_side, chatgpt).status_code == 201


def test_a_provider_has_a_larger_share_of_token_calls(
    app_side: TestClient, remote: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(oauth_api._LIMITS, "token", (2, 60))
    oauth_api.reset_limits()
    form = {"grant_type": "refresh_token", "refresh_token": "rsr_nothing", "client_id": "x"}
    at(monkeypatch, "203.0.113.5")
    assert [app_side.post("/oauth/token", data=form).status_code for _ in range(3)] == [400, 400, 429]
    at(monkeypatch, "provider:openai")
    assert {app_side.post("/oauth/token", data=form).status_code for _ in range(5)} == {400}


def test_a_provider_may_read_more_metadata_documents_at_once(remote: Any) -> None:
    for _ in range(oauth.METADATA_PER_CALLER):
        oauth._take_place("203.0.113.5")
    with pytest.raises(oauth.PageError):
        oauth._take_place("203.0.113.5")
    for _ in range(oauth.METADATA_PER_CALLER):
        oauth._give_place("203.0.113.5")
    for _ in range(oauth.METADATA_PER_PROVIDER):
        oauth._take_place("provider:anthropic")
    with pytest.raises(oauth.PageError):
        oauth._take_place("provider:anthropic")
    for _ in range(oauth.METADATA_PER_PROVIDER):
        oauth._give_place("provider:anthropic")


def test_an_operator_can_give_a_newer_list_of_chatgpts_addresses(
    settings: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """RS_OAUTH_OPENAI_RANGES_FILE: the file as OpenAI serves it; a broken or too wide one is not used."""
    import ipaddress

    snapshot = ipaddress.ip_address(assistant_ranges.OPENAI_SNAPSHOT[0].split("/")[0])
    newer = ipaddress.ip_address("198.51.100.7")
    path = tmp_path / "openai-ranges.json"
    monkeypatch.setattr(settings, "oauth_openai_ranges_file", path)
    path.write_text(json.dumps({"creationTime": "2027-01-01", "prefixes": [{"ipv4Prefix": "198.51.100.0/24"}]}))
    assistant_ranges.forget()
    assert assistant_ranges.provider_of(newer) == "openai" and assistant_ranges.provider_of(snapshot) is None
    for broken in ("not json", json.dumps({"prefixes": [{"ipv4Prefix": "0.0.0.0/0"}]}), json.dumps({"prefixes": []})):
        path.write_text(broken)
        assistant_ranges.forget()
        assert assistant_ranges.provider_of(snapshot) == "openai" and assistant_ranges.provider_of(newer) is None
    monkeypatch.setattr(settings, "oauth_openai_ranges_file", tmp_path / "missing.json")
    assistant_ranges.forget()
    assert assistant_ranges.provider_of(snapshot) == "openai"
    assistant_ranges.forget()
