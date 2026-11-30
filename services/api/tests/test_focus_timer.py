"""The Focus timer in sync across devices (2026-11-30): one shared state per learner with a change number; the first
change wins, a stale device gets the saved timer back, times stay near the server's clock, and a removed or unknown
course is dropped."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from recallspring_api.main import create_app

from .conftest import Api, FrozenClock, make_user

NOW = datetime(2026, 11, 19, 16, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
LENGTHS = {"focus": 45, "short": 10, "long": 15, "rounds": 4, "auto_start": False}


def running(**extra: Any) -> dict[str, Any]:
    return {
        "phase": "focus",
        "round": 2,
        "status": "running",
        "total_ms": 45 * 60_000,
        "remaining_ms": 45 * 60_000,
        "ends_at": NOW_MS + 45 * 60_000,
        "block_id": str(uuid.uuid4()),
        "block_started_at": NOW_MS,
        "focused_ms": 0,
        "running_since": NOW_MS,
        "paused_at": None,
        "course_id": None,
        "lengths": LENGTHS,
        **extra,
    }


def test_the_first_change_wins_and_a_stale_device_gets_the_saved_timer(owner_api: Api, frozen: FrozenClock) -> None:
    empty = owner_api.get("/focus-timer").json()
    assert empty == {"revision": 0, "state": None, "server_time": NOW_MS}

    # The computer starts a block.
    started = running()
    r = owner_api.put("/focus-timer", {"base_revision": 0, "state": started})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 1 and r.json()["state"]["status"] == "running"

    # The phone (which saw revision 1) pauses it.
    frozen.advance(minutes=5)
    paused = running(
        status="paused",
        ends_at=None,
        running_since=None,
        remaining_ms=40 * 60_000,
        focused_ms=5 * 60_000,
        paused_at=NOW_MS + 5 * 60_000,
        block_id=started["block_id"],
    )
    assert owner_api.put("/focus-timer", {"base_revision": 1, "state": paused}).json()["revision"] == 2

    # The computer has not seen that yet and presses Skip: refused, and it gets the phone's state back.
    skipped = running(
        phase="short",
        status="idle",
        ends_at=None,
        running_since=None,
        block_id=None,
        block_started_at=None,
        total_ms=10 * 60_000,
        remaining_ms=10 * 60_000,
    )
    stale = owner_api.put("/focus-timer", {"base_revision": 1, "state": skipped})
    assert stale.status_code == 409 and stale.json()["code"] == "timer_changed"
    saved = stale.json()["details"]["timer"]
    assert saved["revision"] == 2 and saved["state"]["status"] == "paused"
    assert saved["server_time"] == NOW_MS + 5 * 60_000

    # Pressed again after taking the saved state: applied.
    again = owner_api.put("/focus-timer", {"base_revision": 2, "state": skipped})
    assert again.status_code == 200 and again.json()["revision"] == 3
    assert owner_api.get("/focus-timer").json()["state"]["phase"] == "short"

    # A device that never synced cannot overwrite an existing timer either.
    assert owner_api.put("/focus-timer", {"base_revision": 0, "state": started}).status_code == 409


def test_a_broken_or_impossible_timer_is_refused(owner_api: Api, frozen: FrozenClock) -> None:
    def put(state: dict[str, Any]) -> Any:
        return owner_api.put("/focus-timer", {"base_revision": 0, "state": state})

    far = put(running(ends_at=NOW_MS + 3 * 24 * 3600_000))
    assert far.status_code == 422 and far.json()["code"] == "timer_time_out_of_range"
    assert put(running(ends_at=None)).json()["code"] == "timer_state_invalid"
    assert put(running(remaining_ms=50 * 60_000)).json()["code"] == "timer_state_invalid"
    assert put(running(total_ms=181 * 60_000)).status_code == 422
    assert put(running(lengths={**LENGTHS, "rounds": 13})).status_code == 422
    assert put(running(script="<b>x</b>")).status_code == 422
    assert owner_api.get("/focus-timer").json()["revision"] == 0


def test_the_course_is_kept_only_when_it_is_the_learners(owner_api: Api, frozen: FrozenClock) -> None:
    course = owner_api.post("/courses", {"title": "Statistika"}).json()["id"]
    r = owner_api.put("/focus-timer", {"base_revision": 0, "state": running(course_id=course)})
    assert r.json()["state"]["course_id"] == course
    unknown = owner_api.put("/focus-timer", {"base_revision": 1, "state": running(course_id=str(uuid.uuid4()))})
    assert unknown.status_code == 200 and unknown.json()["state"]["course_id"] is None


def test_each_learner_has_their_own_timer(owner_api: Api, frozen: FrozenClock) -> None:
    owner_api.put("/focus-timer", {"base_revision": 0, "state": running()})
    make_user("other")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        assert other.login("other").status_code == 200
        assert other.get("/focus-timer").json()["state"] is None
        assert other.put("/focus-timer", {"base_revision": 0, "state": running()}).json()["revision"] == 1
    assert owner_api.get("/focus-timer").json()["revision"] == 1
