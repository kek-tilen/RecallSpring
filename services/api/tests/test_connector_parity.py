"""What the learner can do in the app, the assistant can do over the connector too (2026-12-06): the shared Focus
timer, the server's own transcription of a recording, and a whole folder imported as a ZIP."""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app

from .conftest import Api, ConnectorApi, FrozenClock, make_user
from .test_transcription import _node, _recording, short_pieces  # noqa: F401  (fixture)

NOW = datetime(2026, 11, 19, 16, 0, tzinfo=UTC)

# ---------------------------------------------------------------- Focus timer


def test_the_assistant_starts_pauses_and_stops_the_shared_timer(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    frozen.set(NOW)
    course = owner_api.post("/courses", {"title": "Biology"}).json()
    assert conn.get("/focus-timer").json()["status"] == "idle"
    started = conn.post("/focus-timer", {"action": "start", "course_id": course["id"]})
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "running" and body["phase"] == "focus" and body["minutes_left"] == 45.0
    assert body["course"] == {"id": course["id"], "title": "Biology"}
    # The learner's devices see the change through the shared state and its change number.
    shared = owner_api.get("/focus-timer").json()
    assert shared["revision"] == 1 and shared["state"]["status"] == "running"
    assert shared["state"]["course_id"] == course["id"]

    frozen.advance(minutes=10)
    paused = conn.post("/focus-timer", {"action": "pause"}).json()
    assert paused["status"] == "paused" and paused["focused_minutes_this_block"] == 10.0
    frozen.advance(minutes=30)  # a pause does not count
    resumed = conn.post("/focus-timer", {"action": "resume"}).json()
    assert resumed["status"] == "running" and resumed["minutes_left"] == 35.0
    frozen.advance(minutes=5)
    stopped = conn.post("/focus-timer", {"action": "stop"}).json()
    assert stopped["status"] == "idle" and stopped["saved_blocks"] == [{"minutes": 15, "completed": False}]
    assert stopped["focused_today_minutes"] == 15
    latest = owner_api.get("/focus/summary").json()["today"]
    assert latest["minutes"] == 15
    # Stopping again saves nothing more.
    assert conn.post("/focus-timer", {"action": "stop"}).json()["saved_blocks"] == []


def test_a_block_that_ran_out_is_saved_once_even_if_a_device_saves_it_too(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    frozen.set(NOW)
    conn.post("/focus-timer", {"action": "start"})
    block = owner_api.get("/focus-timer").json()["state"]["block_id"]
    frozen.advance(minutes=50)  # the 45-minute block ended while nothing was open
    assert conn.get("/focus-timer").json()["status"] == "time_up"
    started = conn.post("/focus-timer", {"action": "start"}).json()
    # The finished block is saved as completed; start skips the short break into the next focus block.
    assert started["saved_blocks"] == [{"minutes": 45, "completed": True}]
    assert started["phase"] == "focus" and started["round"] == 2 and started["status"] == "running"
    # A device that comes back and saves the same block gets the same session, not a second one.
    late = owner_api.post(
        "/focus-sessions",
        {
            "client_session_id": block,
            "course_id": None,
            "started_at": NOW.isoformat(),
            "ended_at": datetime(2026, 11, 19, 16, 45, tzinfo=UTC).isoformat(),
            "planned_minutes": 45,
            "focused_seconds": 45 * 60,
            "completed": True,
        },
    )
    assert late.status_code in (200, 201), late.text
    assert owner_api.get("/focus/summary").json()["today"]["minutes"] == 45


def test_the_timer_only_counts_for_the_learners_own_courses(conn: ConnectorApi, frozen: FrozenClock) -> None:
    frozen.set(NOW)
    make_user("other")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        assert other.login("other").status_code == 200
        foreign = other.post("/courses", {"title": "Not yours"}).json()["id"]
    for course in (foreign, str(uuid.uuid4())):
        r = conn.post("/focus-timer", {"action": "start", "course_id": course})
        assert r.status_code == 404 and r.json()["code"] == "course_not_found"
    assert conn.get("/focus-timer").json()["status"] == "idle"
    assert conn.post("/focus-timer", {"action": "skip"}).status_code == 422


# ---------------------------------------------------------------- transcription


def test_the_assistant_asks_for_a_transcription_and_stops_it(
    owner_api: Api,
    conn: ConnectorApi,
    short_pieces: None,  # noqa: F811
) -> None:
    node = _node(owner_api)
    node.lease()  # a transcriber is online
    source = _recording(owner_api)
    view = conn.get(f"/sources/{source}/transcription").json()
    assert view["available"] is True and view["transcription"] is None
    key = str(uuid.uuid4())
    started = conn.post(f"/sources/{source}/transcription", {"language": "en"}, key=key)
    assert started.status_code == 201, started.text
    again = conn.post(f"/sources/{source}/transcription", {"language": "en"}, key=key)  # a retried call
    assert again.json() == started.json()
    run_pending()
    (piece,) = node.lease()
    node.answer(piece, "Only this.")
    running = conn.get(f"/sources/{source}/transcription").json()["transcription"]
    assert running["status"] == "running" and "lines" not in running and "models" not in running
    stopped = conn.post(f"/transcriptions/{running['id']}/stop").json()["transcription"]
    assert stopped["status"] == "stopped" and stopped["transcript_source_id"]
    assert [c["text"] for c in owner_api.get(f"/sources/{source}/transcript").json()["cues"]] == ["Only this."]


def test_another_learners_recording_is_not_found(conn: ConnectorApi) -> None:
    make_user("other")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        assert other.login("other").status_code == 200
        source = _recording(other)
    assert conn.get(f"/sources/{source}/transcription").status_code == 404
    assert conn.post(f"/sources/{source}/transcription", {}).status_code == 404
    assert conn.post(f"/transcriptions/{uuid.uuid4()}/stop").status_code == 404


# ---------------------------------------------------------------- a whole folder


def _zip(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _post_folder(conn: ConnectorApi, data: dict[str, Any], content: bytes) -> Any:
    headers = {**conn.auth, "Idempotency-Key": str(uuid.uuid4())}
    return conn.client.post(
        "/api/v1/connector/sources/zip", data=data, files={"file": ("folder.zip", content)}, headers=headers
    )


def test_a_folder_is_imported_with_its_sub_folders_below_a_library_path(owner_api: Api, conn: ConnectorApi) -> None:
    course = owner_api.post("/courses", {"title": "Biology"}).json()["id"]
    content = _zip({"Biology/Week 1/slides.md": "# Cells\n\nMembranes.\n", "Biology/notes.txt": "Mine.\n"})
    r = _post_folder(conn, {"course_id": course, "folder": "Lectures"}, content)
    assert r.status_code == 201, r.text
    assert {(s["filename"], s["folder"]) for s in r.json()["imported"]} == {
        ("slides.md", "Lectures / Biology / Week 1"),
        ("notes.txt", "Lectures / Biology"),
    }


def test_a_folder_goes_only_into_the_learners_own_course(conn: ConnectorApi) -> None:
    make_user("other")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        assert other.login("other").status_code == 200
        foreign = other.post("/courses", {"title": "Not yours"}).json()["id"]
    r = _post_folder(conn, {"course_id": foreign}, _zip({"a/b.md": "x"}))
    assert r.status_code == 404
