"""One process per server and the small things (ADR-016 §4 and §10, 2026-12-07): a second API or worker waits a
minute, then refuses to start; sign-in names are stored in small letters (migration 0069, ``rename-user`` for names
that differ only in capitals); a limit per account after many wrong passwords; in Cloud each learner's pages and
waveforms are their own, and no synced folder is offered."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from recallspring_api import cli, singleton
from recallspring_api.db import get_engine, new_session
from recallspring_api.ingest import pages
from recallspring_api.ingest.storage import render_key
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, Source, User
from recallspring_api.security import LoginRateLimiter

from .conftest import PASSWORD, Api, alembic_config, make_user
from .pdfs import make_pdf
from .test_pages import upload

# ---------------------------------------------------------------- one API and one worker per server


@pytest.fixture
def other_process() -> Iterator[Any]:
    """Takes a lock the way another RecallSpring process on the same database would."""
    engine = create_engine(os.environ["RS_DATABASE_URL"], poolclass=NullPool)
    held: list[Connection] = []

    def take(name: str) -> Connection:
        conn = engine.connect()
        got = conn.execute(
            text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": f"recallspring:{name}"}
        ).scalar()
        conn.commit()
        assert got, f"{name} is locked already"
        held.append(conn)
        return conn

    yield take
    for conn in held:
        conn.close()
    for name in ("api", "worker"):
        try:
            singleton.release(name)
        except Exception:  # noqa: BLE001 - a connection a test closed on purpose
            singleton._held.pop(name, None)
    engine.dispose()


def test_a_second_worker_waits_then_refuses(other_process: Any) -> None:
    other = other_process("worker")
    said: list[str] = []
    slept: list[float] = []
    with pytest.raises(singleton.AlreadyRunning) as refused:
        singleton.hold("worker", wait=0.2, sleep=lambda s: slept.append(s) or time.sleep(0.05), say=said.append)
    assert said == ["Waiting for another RecallSpring worker on this database to stop (up to 0.2 s)…"]
    assert slept  # it tried again while waiting
    assert "Another RecallSpring worker already runs against this database. One worker per server" in str(
        refused.value.code
    )
    assert "worker" not in singleton._held

    other.close()  # the old worker stopped (an update): the new one starts
    singleton.hold("worker", wait=0.05, say=said.append)
    assert "worker" in singleton._held
    singleton.hold("worker")  # held already: nothing to do
    singleton.release("worker")
    assert "worker" not in singleton._held


def test_the_api_and_the_worker_have_a_lock_each(other_process: Any) -> None:
    other_process("worker")
    singleton.hold("api", wait=0)  # a worker running is no reason for the API to wait
    singleton.release("api")


def test_a_lost_connection_takes_the_lock_again(other_process: Any) -> None:
    singleton.hold("worker", wait=0)
    singleton._held["worker"].close()  # the database restarted: the lock went with the connection
    singleton.keep("worker")
    assert not singleton._held["worker"].closed
    with pytest.raises(AssertionError):  # it is held again
        other_process("worker")

    singleton._held["worker"].close()
    other_process("worker")  # meanwhile another worker started
    with pytest.raises(singleton.AlreadyRunning):
        singleton.keep("worker")
    assert "worker" not in singleton._held
    singleton.keep("worker")  # not held: nothing to check


def test_the_commands_refuse_a_second_process(
    other_process: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(singleton, "WAIT_SECONDS", 0)
    other_process("worker")
    other_process("api")
    started: list[str] = []
    monkeypatch.setattr("recallspring_api.ingest.jobs.run_worker", lambda: started.append("worker"))
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: started.append("api"))
    assert cli.main(["worker"]) == 1
    assert cli.serve_api("127.0.0.1", 8000, None) == 1
    assert started == []
    err = capsys.readouterr().err
    assert "Another RecallSpring worker already runs" in err and "Another RecallSpring API already runs" in err
    assert cli.main(["worker", "--once"]) == 0  # one round takes no lock (as backups and migrations)


# ---------------------------------------------------------------- sign-in names in small letters


def test_capitals_do_not_matter_when_signing_in(client: TestClient) -> None:
    make_user("ana.b")
    api = Api(client)
    assert api.login("Ana.B").status_code == 200
    assert api.get("/auth/session").json()["user"]["username"] == "ana.b"
    assert Api(TestClient(create_app())).login("  ANA.B ").status_code == 200


def test_names_are_stored_in_small_letters(owner_api: Api) -> None:
    with new_session() as db, pytest.raises(IntegrityError):  # the database keeps them so
        db.add(User(username="Bea", password_hash="x", timezone="UTC"))
        db.commit()
    code = owner_api.post("/server/invitations", {"note": None}).json()["code"]
    with TestClient(create_app()) as anonymous:
        joined = anonymous.post(
            "/api/v1/auth/join",
            json={"code": code, "username": "Marko.K", "password": PASSWORD, "timezone": "Europe/Ljubljana"},
        )
        assert joined.status_code in (200, 201), joined.text
        assert joined.json()["user"]["username"] == "marko.k"


def test_rename_user(capsys: pytest.CaptureFixture[str]) -> None:
    make_user("ana")
    make_user("bea")
    assert cli.main(["rename-user", "ANA", "Ana.Novak"]) == 0
    assert "now signs in as 'ana.novak'" in capsys.readouterr().out
    assert cli.main(["rename-user", "ana.novak", "BEA"]) == 1  # taken
    assert cli.main(["rename-user", "nobody", "someone"]) == 1
    assert cli.main(["rename-user", "bea", "x"]) == 2  # too short
    with new_session() as db:
        assert sorted(db.scalars(select(User.username))) == ["ana.novak", "bea"]
        assert db.scalar(select(AuditEvent.details).where(AuditEvent.action == "user.renamed")) == {"by": "cli"}


def test_migration_0069_stops_on_names_that_differ_only_in_capitals(capsys: pytest.CaptureFixture[str]) -> None:
    get_engine().dispose()
    cfg = alembic_config(os.environ["RS_DATABASE_URL"])
    command.downgrade(cfg, "0068")
    try:
        with get_engine().begin() as conn:
            for name in ("Ana.B", "ana.b", "Marko"):
                conn.execute(
                    text("INSERT INTO users (id, username, password_hash, timezone) VALUES (:i, :n, 'x', 'UTC')"),
                    {"i": uuid.uuid4(), "n": name},
                )
        get_engine().dispose()
        with pytest.raises(RuntimeError) as stopped:
            command.upgrade(cfg, "head")
        assert "Ana.B, ana.b" in str(stopped.value) and "Nothing was changed" in str(stopped.value)
        with get_engine().connect() as conn:  # nothing was changed
            assert sorted(conn.scalars(text("SELECT username FROM users"))) == ["Ana.B", "Marko", "ana.b"]
        assert cli.main(["rename-user", "Ana.B", "ana.b2"]) == 0  # the exact spelling picks one
        get_engine().dispose()
    finally:
        command.upgrade(cfg, "head")
    with get_engine().connect() as conn:
        assert sorted(conn.scalars(text("SELECT username FROM users"))) == ["ana.b", "ana.b2", "marko"]


# ---------------------------------------------------------------- a limit per account


def test_many_wrong_passwords_for_one_account_wait_from_any_address(owner_api: Api) -> None:
    app = create_app()
    app.state.login_limiter = LoginRateLimiter(1000, 900)  # as if each guess came from another address
    app.state.account_limiter = LoginRateLimiter(3, 900)
    make_user("marko")
    with TestClient(app) as c:
        guesser = Api(c)
        assert [guesser.login("Marko", "wrong password").status_code for _ in range(3)] == [401, 401, 401]
        r = guesser.login("marko")  # even the right password waits now
        assert r.status_code == 429 and r.json()["code"] == "too_many_attempts_account"
        assert r.json()["message"] == (
            "Too many failed sign-ins for this account. Try again in 15 minutes, or sign in with a passkey or a "
            "sign-in link from the operator."
        )
        assert guesser.login("owner").status_code == 200  # other accounts are not affected
        assert [guesser.login("nobody", "x").status_code for _ in range(4)] == [401, 401, 401, 429]  # same for any name

        user = make_user("bea")
        assert owner_api.post("/auth/confirm", {"password": PASSWORD}).status_code == 200
        link = owner_api.post(f"/server/accounts/{user.id}/sign-in-link", {"checked": "other"}).json()["code"]
        for _ in range(3):
            guesser.login("bea", "wrong password")
        assert guesser.login("bea").json()["code"] == "too_many_attempts_account"
        new = "a brand new password"
        used = c.post("/api/v1/auth/sign-in-link/use", json={"code": link, "new_password": new})
        assert used.status_code == 200  # a sign-in link still works ...
        assert guesser.login("bea", new).status_code == 200  # ... and the new password at once


def test_the_right_password_clears_earlier_guesses() -> None:
    app = create_app()
    app.state.account_limiter = LoginRateLimiter(3, 900)
    make_user("marko")
    with TestClient(app) as c:
        api = Api(c)
        assert [api.login("marko", "wrong password").status_code for _ in range(2)] == [401, 401]
        assert api.login("marko").status_code == 200
        assert api.login("marko", "wrong password").status_code == 401  # counting starts again


# ---------------------------------------------------------------- Cloud: caches and the synced folder


def _me(api: Api) -> uuid.UUID:
    return uuid.UUID(api.get("/auth/session").json()["user"]["id"])


def test_render_keys() -> None:
    sha, a, b = "ab" * 32, uuid.uuid4(), uuid.uuid4()
    assert render_key(a, sha) == render_key(b, sha) == sha  # a server of one's own draws a file once
    with pytest.raises(ValueError):
        render_key(a, "../" + sha[3:])


def test_in_cloud_each_learner_has_their_own_pages(owner_api: Api, settings: Any) -> None:
    settings.deployment = "cloud"
    try:
        pdf = make_pdf([f"Shared lecture {uuid.uuid4().hex}"])
        mine = upload(owner_api, "lecture.pdf", pdf)
        key = render_key(_me(owner_api), mine["sha256"])
        assert key != mine["sha256"] and len(key) == 64
        assert owner_api.get(f"/sources/{mine['id']}/pages/1").status_code == 200
        assert pages.pages_dir(key).is_dir() and not pages.pages_dir(mine["sha256"]).exists()

        make_user("bea")
        with TestClient(create_app()) as c:
            bea = Api(c)
            assert bea.login("bea").status_code == 200
            theirs = upload(bea, "same.pdf", pdf)
            their_key = render_key(_me(bea), theirs["sha256"])
            assert their_key != key and not pages.pages_dir(their_key).exists()  # nothing shows they have it too
            assert bea.get(f"/sources/{theirs['id']}/pages/1").status_code == 200
            assert pages.pages_dir(their_key).is_dir()
            assert bea.get("/settings/space").json()["kinds"]["derived"] > 0

            assert bea.post("/sources/delete", {"source_ids": [theirs["id"]]}).status_code == 200
            assert bea.post("/deleted/purge", {"confirm": "delete", "all": True}).status_code == 200
            assert not pages.pages_dir(their_key).exists()  # their pages went with their file
            assert pages.pages_dir(key).is_dir()  # not someone else's
            assert bea.get("/settings/space").json()["kinds"]["derived"] == 0
        with new_session() as db:
            assert db.scalar(select(Source.id).where(Source.id == uuid.UUID(mine["id"]))) is not None
    finally:
        settings.deployment = "self_hosted"


def test_no_synced_folder_for_your_cloud_folder_in_cloud(owner_api: Api, settings: Any) -> None:
    settings.deployment = "cloud"
    try:
        view = owner_api.get("/drive").json()
        assert view["available"]["folder"] is False
        sf = view["synced_folder"]
        assert sf["offered"] is False and sf["can_choose"] is False and sf["suggestions"] == []
        for r in (
            owner_api.post("/drive/folder/check", {"path": "C:/Sync"}),
            owner_api.put("/drive/folder", {"path": "C:/Sync"}),
            owner_api.post("/drive/folder/connect"),
        ):
            assert r.status_code == 409 and r.json()["code"] == "drive_folder_not_offered"
            assert "it would be a folder of the server's operator, not yours" in r.json()["message"]
    finally:
        settings.deployment = "self_hosted"
    assert owner_api.get("/drive").json()["synced_folder"]["offered"] is True
