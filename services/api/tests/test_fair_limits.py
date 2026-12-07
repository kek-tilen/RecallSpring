"""Fair turns and per-learner limits (ADR-016 §7, 2026-12-07): the worker takes learners in turns with one job
running per learner, a running job renews its lease, the server's own work runs beside the queue, each learner has
a per-minute request limit, pages are drawn in per-learner slots, and refused connector tokens are remembered."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api import clock, connector_auth, limits
from recallspring_api.db import new_session
from recallspring_api.errors import ApiError
from recallspring_api.ingest import jobs
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app
from recallspring_api.models import Job, Source

from .conftest import Api, ConnectorApi, make_user
from .test_sources import course


def _learner(name: str) -> tuple[TestClient, Api]:
    make_user(name)
    client = TestClient(create_app())
    api = Api(client)
    assert api.login(name).status_code == 200
    return client, api


def _paste(api: Api, cid: str, title: str) -> str:
    r = api.paste(cid, f"# {title}\n\nSome text about {title}.", title=title)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _order(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The source ids in the order the worker starts reading them."""
    seen: list[str] = []
    real = jobs._start_extract

    def spy(db: Any, job: Job) -> Any:
        seen.append(job.payload["source_id"])
        return real(db, job)

    monkeypatch.setattr(jobs, "_start_extract", spy)
    return seen


# ---------------------------------------------------------------- fair turns


def test_learners_take_turns(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    cid = course(owner_api)
    a = [_paste(owner_api, cid, f"A{n}") for n in range(3)]
    client, other = _learner("bea")
    with client:
        b = _paste(other, course(other), "B0")
    seen = _order(monkeypatch)
    assert run_pending() == 4
    assert seen == [a[0], b, a[1], a[2]]  # B's one file does not wait for all of A's


def test_one_job_runs_per_learner(owner_api: Api) -> None:
    cid = course(owner_api)
    a = [_paste(owner_api, cid, f"A{n}") for n in range(2)]
    client, other = _learner("bea")
    with client:
        b = _paste(other, course(other), "B0")
    with new_session() as db:
        first = jobs._claim(db)
        db.commit()
        assert first is not None and first.payload["source_id"] == a[0]
        second = jobs._claim(db)  # A has one running: B's turn, not A's second file
        db.commit()
        assert second is not None and second.payload["source_id"] == b
        assert jobs._claim(db) is None  # both learners are busy
        db.commit()
        # A's worker died: once its lease runs out, that job is taken up again (still A's only running job)
        row = db.get(Job, first.id)
        assert row is not None
        row.locked_until = clock.now() - timedelta(seconds=1)
        db.commit()
        again = jobs._claim(db)
        db.commit()
        assert again is not None and again.id == first.id and again.attempts == 2


def test_a_running_job_renews_its_lease(owner_api: Api, monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    monkeypatch.setattr(settings, "job_lease_seconds", 5)  # renewed every second
    _paste(owner_api, course(owner_api), "Long")
    leases: list[Any] = []

    def slow_read(*_: Any) -> Any:
        with new_session() as db:
            leases.append(db.scalar(select(Job.locked_until)))
        time.sleep(1.6)
        with new_session() as db:
            leases.append(db.scalar(select(Job.locked_until)))
        return real(*_)

    real = jobs.run_extraction
    monkeypatch.setattr(jobs, "run_extraction", slow_read)
    assert run_pending() == 1
    assert leases[1] > leases[0]  # pushed forward while the job ran
    with new_session() as db:
        job = db.scalar(select(Job))
        assert job is not None and job.state == "succeeded" and job.locked_until is None and job.attempts == 1
        assert job.started_at is not None
    assert jobs.renew(job.id, 60) is False  # a finished job is not renewed


def test_server_work_runs_beside_the_learners_queue(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = _paste(owner_api, course(owner_api), "During a backup")
    started, release = threading.Event(), threading.Event()

    def long_backup(_due: dict[str, float]) -> None:
        started.set()
        release.wait(10)

    monkeypatch.setattr(jobs, "server_round", long_backup)

    def read() -> bool:
        with new_session() as db:
            src = db.get(Source, uuid.UUID(sid))
            return src is not None and src.parse_state == "ready"

    deadline = time.monotonic() + 10

    def should_stop() -> bool:
        if time.monotonic() > deadline:
            return True
        return started.is_set() and read()

    jobs.run_worker(poll_seconds=0.05, should_stop=should_stop)
    assert not release.is_set() and read()  # the file was read while the "backup" still ran
    release.set()


def test_files_ahead_counts_only_the_learners_own(owner_api: Api) -> None:
    cid = course(owner_api)
    ids = [_paste(owner_api, cid, f"File {n}") for n in range(3)]
    client, other = _learner("bea")
    with client:
        theirs = _paste(other, course(other), "Theirs")
        assert other.get(f"/sources/{theirs}").json()["files_ahead"] == 0
    assert [owner_api.get(f"/sources/{i}").json()["files_ahead"] for i in ids] == [0, 1, 2]
    run_pending()
    view = owner_api.get(f"/sources/{ids[2]}").json()
    assert view["parse_state"] == "ready" and view["files_ahead"] is None


def test_the_operator_sees_the_queue_in_numbers(owner_api: Api) -> None:
    cid = course(owner_api)
    _paste(owner_api, cid, "One")
    _paste(owner_api, cid, "Two")
    bg = owner_api.get("/server").json()["background"]
    assert bg["waiting"] == 2 and bg["learners"] == 1 and bg["longest_wait_seconds"] >= 0
    assert bg["limited_today"] == {"times": 0, "learners": 0} and bg["worker"] in ("unknown", "running", "stopped")
    assert "File" not in str(bg) and "One" not in str(bg)  # numbers only


# ---------------------------------------------------------------- requests per learner


def test_the_limiter_slides() -> None:
    now = [0.0]
    lim = limits.RequestLimiter(3, now=lambda: now[0])
    assert [lim.hit("a") for _ in range(3)] == [None, None, None]
    assert lim.hit("a") == 60 and lim.hit("b") is None  # another learner has their own
    now[0] = 59.5
    assert lim.hit("a") == 1
    now[0] = 60.0
    assert lim.hit("a") is None  # the first request left the window


def test_a_learner_over_the_limit_waits(
    owner_api: Api, token: str, client: TestClient, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    monkeypatch.setattr(settings, "learner_requests_per_minute", 3)
    limits.reset()
    try:
        assert [owner_api.get("/courses").status_code for _ in range(3)] == [200, 200, 200]
        r = owner_api.get("/courses")
        assert r.status_code == 429 and r.json()["code"] == "too_many_requests"
        wait = r.json()["details"]["retry_after"]
        assert 1 <= wait <= 60 and r.headers["Retry-After"] == str(wait)
        assert f"Wait {wait} second" in r.json()["message"]
        with TestClient(create_app()) as c:  # the assistant counts towards the same learner
            r = ConnectorApi(c, token).get("/courses")
            assert r.status_code == 429 and r.json()["code"] == "too_many_requests"
        learner, other = _learner("bea")
        with learner:
            assert other.get("/courses").status_code == 200  # another learner is not affected
        assert limits.limited.view() == {"times": 2, "learners": 1}
    finally:
        limits.reset()


# ---------------------------------------------------------------- connector tokens


def test_a_refused_token_is_answered_without_the_database(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    connector_auth.forget_refused()
    bad = ConnectorApi(client, "rsc_" + "x" * 43)
    assert bad.get("/courses").json()["code"] == "connector_token_invalid"

    def no_lookup(*_: Any, **__: Any) -> Any:
        raise AssertionError("the database was asked again")

    monkeypatch.setattr(connector_auth, "select", no_lookup)
    r = bad.get("/courses")
    assert r.status_code == 401 and r.json()["code"] == "connector_token_invalid"
    connector_auth.forget_refused()


def test_refusals_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    connector_auth.forget_refused()
    monkeypatch.setattr(connector_auth, "REFUSED_MAX", 3)
    for n in range(5):
        connector_auth.remember_refused(f"h{n}")
    assert list(connector_auth._refused) == ["h2", "h3", "h4"]
    assert connector_auth.refused_recently("h4") and not connector_auth.refused_recently("h0")
    connector_auth.forget_refused()


# ---------------------------------------------------------------- drawing slots


def test_drawing_takes_turns_per_learner_and_on_the_server() -> None:
    slots = limits._DrawSlots(2)
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    running: dict[str, int] = {"all": 0}
    most: dict[str, int] = {}

    async def draw(user: uuid.UUID) -> None:
        async with slots.slot(user):
            for key in (str(user), "all"):
                running[key] = running.get(key, 0) + 1
                most[key] = max(most.get(key, 0), running[key])
            await asyncio.sleep(0.01)
            for key in (str(user), "all"):
                running[key] -= 1

    async def main() -> None:
        await asyncio.gather(*[draw(u) for u in (a, a, a, b, b, c, c)])

    asyncio.run(main())
    assert most["all"] == 2 and most[str(a)] == most[str(b)] == most[str(c)] == 1
    assert slots.learners == {}  # nothing is kept once everyone has drawn


def test_waiting_too_long_for_a_drawing_slot_says_so() -> None:
    slots = limits._DrawSlots(1)
    a = uuid.uuid4()

    async def main() -> str:
        async def hold() -> None:
            async with slots.slot(a):
                await asyncio.sleep(0.3)

        holder = asyncio.create_task(hold())
        await asyncio.sleep(0.01)
        try:
            async with slots.slot(a, wait=0.05):
                return "drew"
        except ApiError as exc:
            return exc.code
        finally:
            await holder

    assert asyncio.run(main()) == "drawing_busy"
    assert slots.learners == {}
