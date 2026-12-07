"""The remote connector (recallspring-mcp --http): a token on every request, checked with the API, sessions bound
to their token, and the same tools with the request's own token (no network, no database)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from mcp.server.transport_security import TransportSecuritySettings
from starlette.testclient import TestClient

from recallspring_mcp import server
from recallspring_mcp.client import RecallSpringClient
from recallspring_mcp.remote import build_app, security_for, token_from

GOOD, OTHER = "rsc_good", "rsc_other"
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "codex", "version": "1"}},
}


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []  # (path, token)

    def handler(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "")[7:]
        path = request.url.path.removeprefix("/api/v1/connector")
        self.calls.append((path, token))
        if token not in (GOOD, OTHER):
            return httpx.Response(401, json={"code": "connector_token_invalid", "message": "Revoked."})
        if path == "/hello":
            return httpx.Response(200, json={"client": "codex"})
        if path == "/courses":
            return httpx.Response(200, json=[{"id": "k1", "title": f"Course for {token}"}])
        return httpx.Response(404, json={"code": "not_found", "message": "Not found."})


@pytest.fixture
def fake() -> Any:
    api = FakeApi()
    server._remote = True
    yield api
    server._remote = False


@pytest.fixture
def http(fake: FakeApi) -> Any:
    def client_for(token: str) -> RecallSpringClient:
        return RecallSpringClient("http://127.0.0.1:4318", token, transport=httpx.MockTransport(fake.handler))

    security = TransportSecuritySettings(allowed_hosts=["testserver"], allowed_origins=["https://study.example.org"])
    with TestClient(build_app(server.mcp, client_for, security)) as c:
        yield c


def bearer(token: str, session: str | None = None) -> dict[str, str]:
    return {**ACCEPT, "Authorization": f"Bearer {token}", **({"mcp-session-id": session} if session else {})}


def connect(http: TestClient, token: str = GOOD) -> str:
    r = http.post("/mcp", json=INIT, headers=bearer(token))
    assert r.status_code == 200, r.text
    session = r.headers["mcp-session-id"]
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert http.post("/mcp", json=note, headers=bearer(token, session)).status_code == 202
    return session


def call(http: TestClient, token: str, session: str, tool: str) -> httpx.Response:
    body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": {}}}
    return http.post("/mcp", json=body, headers=bearer(token, session))


def test_a_request_without_a_connector_token_is_refused(http: TestClient, fake: FakeApi) -> None:
    r = http.post("/mcp", json=INIT, headers=ACCEPT)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    r = http.post("/mcp", json=INIT, headers=bearer("sk-not-ours"))
    assert r.status_code == 401 and r.json()["error"] == "invalid_token"
    assert fake.calls == []  # neither reached the API


def test_a_revoked_token_is_refused_by_the_api_check(http: TestClient, fake: FakeApi) -> None:
    r = http.post("/mcp", json=INIT, headers=bearer("rsc_revoked"))
    assert r.status_code == 401 and "revoked" in r.json()["error_description"]
    assert fake.calls == [("/hello", "rsc_revoked")]


def test_a_refused_token_is_answered_without_the_api_for_a_minute(http: TestClient, fake: FakeApi) -> None:
    """ADR-016 §7: a client that keeps sending a wrong token costs one API check a minute, not one per request."""
    for _ in range(5):
        r = http.post("/mcp", json=INIT, headers=bearer("rsc_revoked"))
        assert r.status_code == 401 and r.json()["error"] == "invalid_token"
    assert fake.calls == [("/hello", "rsc_revoked")]
    connect(http)  # a good token is unaffected
    assert fake.calls[-1] == ("/hello", GOOD)


def test_tools_use_the_token_of_the_request(http: TestClient, fake: FakeApi) -> None:
    session = connect(http)
    r = call(http, GOOD, session, "list_courses")
    assert r.status_code == 200 and "Course for rsc_good" in r.text
    assert fake.calls == [("/hello", GOOD), ("/courses", GOOD)]  # the token is checked once, then remembered


def test_claude_can_send_the_token_as_x_api_key(http: TestClient, fake: FakeApi) -> None:
    # Claude's custom connectors keep Authorization for OAuth; a fixed credential goes under x-api-key (2026-11-29)
    for value in (GOOD, f"Bearer {GOOD}", f" {GOOD} "):
        r = http.post("/mcp", json=INIT, headers={**ACCEPT, "X-API-Key": value})
        assert r.status_code == 200, (value, r.text)
    r = http.post("/mcp", json=INIT, headers={**ACCEPT, "X-API-Key": "sk-not-ours"})
    assert r.status_code == 401 and r.json()["error"] == "invalid_token"
    assert {t for _, t in fake.calls} == {GOOD}  # the bad key never reached the API


def test_token_from_prefers_the_authorization_header() -> None:
    both = {b"authorization": f"Bearer {GOOD}".encode(), b"x-api-key": OTHER.encode()}
    assert token_from(both) == GOOD
    assert token_from({b"authorization": b"Basic abc", b"x-api-key": OTHER.encode()}) == OTHER
    assert token_from({}) == ""


def test_a_session_belongs_to_its_token(http: TestClient, fake: FakeApi) -> None:
    session = connect(http)
    r = call(http, OTHER, session, "list_courses")  # a valid token, but not this session's
    assert r.status_code == 404 and r.json()["error"] == "session_not_found"
    assert ("/courses", OTHER) not in fake.calls and ("/courses", GOOD) not in fake.calls


def test_without_a_request_token_remote_mode_never_reads_a_token_file(fake: FakeApi) -> None:
    with pytest.raises(server.ConnectorError):
        server.get_client()


def test_only_the_public_address_and_this_computer_may_call() -> None:
    s = security_for("https://study.example.org", 4319)
    assert s.allowed_hosts == ["study.example.org", "127.0.0.1:4319", "localhost:4319"]
    assert s.allowed_origins == ["https://study.example.org"] and s.enable_dns_rebinding_protection


# ---------------------------------------------------------------- assistants that sign in (OAuth, ADR-016 §9)

SIGNED_IN = "rso_signed-in"
METADATA = "https://study.example.org/.well-known/oauth-protected-resource/mcp"


def test_a_request_without_a_token_is_told_where_to_sign_in(fake: FakeApi) -> None:
    security = TransportSecuritySettings(allowed_hosts=["testserver"], allowed_origins=["https://study.example.org"])
    app = build_app(server.mcp, lambda t: RecallSpringClient("http://x", t), security, resource_metadata=METADATA)
    with TestClient(app) as c:
        r = c.post("/mcp", json=INIT, headers=ACCEPT)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == f'Bearer realm="RecallSpring", resource_metadata="{METADATA}"'
        r = c.post("/mcp", json=INIT, headers=bearer("sk-not-ours"))
        assert f'error="invalid_token", resource_metadata="{METADATA}"' in r.headers["www-authenticate"]


def test_a_signed_in_assistant_is_accepted_only_until_its_token_ends(fake: FakeApi) -> None:
    now = [1000.0]
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "")[7:]
        calls.append(token)
        if token == SIGNED_IN and now[0] < 1060:
            return httpx.Response(200, json={"client": "claude", "expires_in": 30})
        return httpx.Response(401, json={"code": "connector_token_invalid", "message": "Expired."})

    def client_for(token: str) -> RecallSpringClient:
        return RecallSpringClient("http://127.0.0.1:4318", token, transport=httpx.MockTransport(handler))

    security = TransportSecuritySettings(allowed_hosts=["testserver"], allowed_origins=["https://study.example.org"])
    with TestClient(build_app(server.mcp, client_for, security, clock=lambda: now[0])) as c:
        assert c.post("/mcp", json=INIT, headers=bearer(SIGNED_IN)).status_code == 200
        now[0] += 20  # within its 30 seconds: not asked again
        assert c.post("/mcp", json=INIT, headers=bearer(SIGNED_IN)).status_code == 200
        assert calls == [SIGNED_IN]
        now[0] += 45  # past its end (well before the usual 5 minutes): asked again, and the API refuses it
        r = c.post("/mcp", json=INIT, headers=bearer(SIGNED_IN))
        assert r.status_code == 401 and r.json()["error"] == "invalid_token"
        assert calls == [SIGNED_IN, SIGNED_IN]
