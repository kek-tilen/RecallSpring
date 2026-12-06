"""One job never stops the worker for everyone (2026-12-06): text PostgreSQL refuses is made storable,
any error of a job is that job's error, a job whose worker died on every attempt is given up, and a failing round
of the worker loop is logged and followed by the next."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from recallspring_api import clock
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.ingest import jobs
from recallspring_api.ingest.jobs import run_pending, storable
from recallspring_api.models import Job

from .conftest import Api, FrozenClock
from .test_sources import course

# A notebook whose printed output holds a NUL character: the file itself has no NUL byte (a JSON escape).
NUL_NOTEBOOK = (
    b'{"cells": [{"cell_type": "code", "source": ["print(data)"], "metadata": {}, "execution_count": 1, '
    b'"outputs": [{"output_type": "stream", "name": "stdout", "text": ["a\\u0000b"]}]}], '
    b'"metadata": {"kernelspec": {"language": "python", "name": "python3"}}, "nbformat": 4, "nbformat_minor": 5}'
)


def _job() -> Job:
    with new_session() as db:
        job = db.scalar(select(Job).order_by(Job.created_at.desc()))
        assert job is not None
        db.expunge(job)
        return job


def test_text_postgresql_refuses_keeps_its_length() -> None:
    assert storable("a\x00b") == "a�b"
    assert storable("x\ud800y") == "x�y"
    assert storable("Čšž ok") == "Čšž ok"


def test_a_notebook_printing_a_nul_is_read_and_stored(owner_api: Api) -> None:
    created = owner_api.upload(course(owner_api), "week1.ipynb", NUL_NOTEBOOK).json()
    assert run_pending() >= 1
    src = owner_api.get(f"/sources/{created['id']}").json()
    assert src["parse_state"] == "ready", src
    text = " ".join(s["text"] for s in owner_api.sections(created["id"]))
    assert "\x00" not in text and "a�b" in text


def test_an_unexpected_error_is_the_jobs_error_not_the_workers(
    owner_api: Api, frozen: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("disk full while cutting")

    monkeypatch.setattr(jobs, "run_extraction", broken)
    created = owner_api.paste(course(owner_api), "Text whose extraction breaks.").json()
    for _ in range(get_settings().job_max_attempts):
        assert run_pending() == 1  # never raises
        frozen.advance(minutes=10)
    job = _job()
    assert job.state == "failed" and job.last_error == "unexpected_error" and job.attempts == 3
    src = owner_api.get(f"/sources/{created['id']}").json()
    assert src["parse_state"] == "failed" and src["parse_error"] == "unexpected_error"


def test_a_result_that_cannot_be_stored_fails_the_job(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise ValueError("cannot store this")

    monkeypatch.setattr(jobs, "_finish_extract", refuse)
    owner_api.paste(course(owner_api), "Text whose sections cannot be stored.")
    assert run_pending() == 1
    job = _job()
    assert job.state == "queued" and job.last_error == "store_failed"


def test_a_job_whose_worker_died_every_time_is_given_up(owner_api: Api, frozen: FrozenClock) -> None:
    created = owner_api.paste(course(owner_api), "Text the worker never finished.").json()
    with new_session() as db:
        job = db.scalar(select(Job))
        assert job is not None
        job.state, job.attempts = "running", get_settings().job_max_attempts
        job.locked_until = clock.now() - timedelta(seconds=1)  # the lease ran out: its worker stopped
        db.commit()
    assert run_pending() == 0  # given up, not run again
    job = _job()
    assert job.state == "failed" and job.last_error == "worker_stopped"
    src = owner_api.get(f"/sources/{created['id']}").json()
    assert src["parse_state"] == "failed" and src["parse_error"] == "worker_stopped"


def test_a_failing_round_does_not_end_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    rounds: list[int] = []

    def flaky(_due: dict[str, float]) -> bool:
        rounds.append(1)
        if len(rounds) == 1:
            raise ConnectionError("the database restarts")
        return False

    monkeypatch.setattr(jobs, "_round", flaky)
    monkeypatch.setattr(jobs.time, "sleep", lambda _s: None)
    jobs.run_worker(poll_seconds=0, should_stop=lambda: len(rounds) >= 3)
    assert len(rounds) == 3
