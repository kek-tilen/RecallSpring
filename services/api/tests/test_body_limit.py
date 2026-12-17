"""Bodies are bounded before they are read, big ones only from signed-in callers, and password hashing runs only a
few at a time (2026-12-06): an anonymous request can no longer fill the temp space or the API's memory."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from recallspring_api import body_limit, security
from recallspring_api.body_limit import BodyLimit
from recallspring_api.config import get_settings
from recallspring_api.errors import ApiError
from recallspring_api.main import create_app
from recallspring_api.security import LoginRateLimiter

from .conftest import Api, ConnectorApi, make_user
from .test_sources import course


def _spooled() -> list[Path]:
    return list((get_settings().storage_dir / "tmp").iterdir())


def test_an_anonymous_upload_is_refused_before_it_is_read(client: TestClient) -> None:
    before = _spooled()
    r = client.post(
        "/api/v1/sources",
        data={"course_id": "00000000-0000-4000-8000-000000000000"},
        files={"file": ("big.pdf", b"%PDF-1.7\n" + b"x" * 300_000)},
    )
    assert r.status_code == 401 and r.json()["code"] == "not_authenticated"
    assert r.json()["request_id"] == r.headers["x-request-id"] != "-"
    assert _spooled() == before  # nothing was written
    big_login = client.post("/api/v1/auth/login", json={"username": "x" * 200_000, "password": "p"})
    assert big_login.status_code == 401 and big_login.json()["code"] == "not_authenticated"
    small_login = client.post("/api/v1/auth/login", json={"username": "nobody", "password": "wrong-password"})
    assert small_login.status_code == 401 and small_login.json()["code"] == "invalid_credentials"


def test_a_body_larger_than_its_route_allows_is_refused(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "max_upload_bytes", 200_000)
    monkeypatch.setattr(settings, "max_json_body_bytes", 100_000)
    k = course(owner_api)
    too_big = owner_api.upload(k, "notes.md", b"# Notes\n" + b"x" * 400_000)
    assert too_big.status_code == 413 and too_big.json()["code"] == "body_too_large"
    paste = owner_api.post("/sources/text", {"course_id": k, "title": "Long", "text": "y" * 150_000})
    assert paste.status_code == 413 and paste.json()["code"] == "body_too_large"
    fits = owner_api.post("/sources/text", {"course_id": k, "title": "Short", "text": "y" * 80_000})
    assert fits.status_code == 201, fits.text


def test_a_connector_token_may_send_a_big_body(conn: ConnectorApi, owner_api: Api) -> None:
    k = course(owner_api)
    r = conn.post("/sources/text", {"course_id": k, "title": "Pasted", "text": "z" * 200_000})
    assert r.status_code == 201, r.text
    revoked = TestClient(create_app())
    bad = revoked.post(
        "/api/v1/connector/sources/text",
        json={"course_id": k, "title": "Pasted", "text": "z" * 200_000},
        headers={"Authorization": "Bearer rsc_not_a_token"},
    )
    assert bad.status_code == 401 and bad.json()["code"] == "not_authenticated"


def test_a_body_longer_than_it_said_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(body_limit, "_signed_in", lambda _h: True)
    monkeypatch.setattr(get_settings(), "max_json_body_bytes", 1000)
    read: list[int] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            read.append(len(message["body"]))
            if not message.get("more_body"):
                return

    chunks = [{"type": "http.request", "body": b"a" * 600, "more_body": True}] * 3

    async def receive() -> Any:
        return chunks.pop(0)

    sent: list[Any] = []

    async def send(m: Any) -> None:
        sent.append(m)

    scope = {"type": "http", "method": "POST", "path": "/api/v1/notes", "headers": []}  # no Content-Length
    asyncio.run(BodyLimit(app)(scope, receive, send))
    assert read == [600]  # the second chunk went over: stopped there
    assert sent[0]["status"] == 413  # answered, not an unhandled error (2026-12-08)
    assert json.loads(sent[1]["body"])["code"] == "body_too_large"


def test_only_a_few_passwords_are_hashed_at_once(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    make_user("owner")
    monkeypatch.setattr(security, "HASH_WAIT_SECONDS", 0.05)
    held = [security._hash_slots.acquire() for _ in range(security.HASH_SLOTS)]  # noqa: SLF001 - fill the slots
    try:
        with pytest.raises(ApiError) as busy:
            security.verify_password(None, "anything")
        assert busy.value.status == 429 and busy.value.code == "sign_in_busy"
        r = Api(client).login("owner")
        assert r.status_code == 429 and r.json()["code"] == "sign_in_busy"
    finally:
        for _ in held:
            security._hash_slots.release()  # noqa: SLF001
    assert Api(client).login("owner").status_code == 200


def test_hashing_waits_for_a_free_slot() -> None:
    order: list[str] = []
    security._hash_slots.acquire()  # noqa: SLF001 - one slot busy, one free: both calls below still finish
    try:
        t = threading.Thread(target=lambda: (security.verify_password(None, "a"), order.append("checked")))
        t.start()
        t.join(timeout=30)
    finally:
        security._hash_slots.release()  # noqa: SLF001
    assert order == ["checked"]


def test_old_failures_are_forgotten_without_the_same_key_coming_back() -> None:
    """2026-12-17: one-off failures of many keys leave memory once their window has passed, when any
    other key is checked; nobody has to try the same name again."""
    now = [1000.0]
    limiter = LoginRateLimiter(max_failures=3, window_seconds=60, clock=lambda: now[0])
    for n in range(500):
        limiter.record_failure(f"10.0.0.{n % 250}|guess{n}")
    assert len(limiter) == 500
    now[0] += 30
    assert not limiter.blocked("10.0.0.9|someone")
    assert len(limiter) == 500  # still inside the window: kept
    now[0] += 31
    assert not limiter.blocked("10.0.0.9|someone")
    assert len(limiter) == 0
    for _ in range(3):
        limiter.record_failure("10.0.0.1|owner")
    now[0] += 59
    assert limiter.blocked("10.0.0.1|owner")  # recent failures still count


def test_the_sign_in_limiter_forgets_keys_without_failures() -> None:
    limiter = LoginRateLimiter(max_failures=3, window_seconds=60)
    for n in range(1000):
        assert not limiter.blocked(f"10.0.0.1|user{n}")
    assert limiter._failures == {}  # noqa: SLF001
    for _ in range(3):
        limiter.record_failure("10.0.0.1|owner")
    assert limiter.blocked("10.0.0.1|owner") and len(limiter._failures) == 1  # noqa: SLF001
