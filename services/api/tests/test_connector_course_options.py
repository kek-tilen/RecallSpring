"""Course details, the study mix, the cheat sheet's layout and a file's processing or transcript through the
connector (2026-12-06): only what is sent changes, each change audited with ``via: connector``, never another
learner's."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent

from .conftest import Api, ConnectorApi, FrozenClock, in_days, make_user
from .test_transcription import _recording

VTT = b"WEBVTT\n\n00:00:00.000 --> 00:00:04.000\nCells divide.\n"


def _audits(action: str) -> list[AuditEvent]:
    with new_session() as db:
        return list(db.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def _other() -> Api:
    make_user("other")
    other = Api(TestClient(create_app()))
    assert other.login("other").status_code == 200
    return other


def test_a_course_is_changed_only_where_asked(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    course = owner_api.post("/courses", {"title": "Networks", "description": "Ports and protocols"}).json()["id"]
    r = conn.post(
        f"/courses/{course}/update",
        {
            "title": "Networks II",
            "color": "violet",
            "facts_pace": {"per_day": 25},
            "exam_style": {"rule": "penalty", "count_display": "shown"},
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["course"]["title"] == "Networks II" and body["course"]["description"] == "Ports and protocols"
    assert body["course"]["color"] == "violet" and body["facts"]["pace"]["per_day"] == 25
    assert body["exam_style"]["rule"] == "penalty" and body["exam_style"]["count_display"] == "shown"
    assert sorted(body["changed"]) == ["color", "exam_style", "facts_pace", "title"]
    (updated,) = _audits("course.updated")
    assert updated.details["via"] == "connector" and updated.details["title"]["to"] == "Networks II"
    (style,) = _audits("course.exam_style_set")
    assert style.details["via"] == "connector"
    web = owner_api.get(f"/courses/{course}").json()
    assert web["title"] == "Networks II" and web["color"] == "violet"
    # Nothing else is accepted, and a pace cannot be both.
    assert conn.post(f"/courses/{course}/update", {"archived": True}).status_code == 422
    both = conn.post(f"/courses/{course}/update", {"facts_pace": {"per_day": 5, "no_limit": True}})
    assert both.status_code == 422 and both.json()["code"] == "facts_pace_conflict"
    foreign = _other().post("/courses", {"title": "Theirs"}).json()["id"]
    assert conn.post(f"/courses/{foreign}/update", {"title": "Mine now"}).status_code == 404


def test_the_study_mix_is_read_and_changed(owner_api: Api, conn: ConnectorApi) -> None:
    before = conn.get("/study/options").json()
    assert set(before) == {"maintenance_percent", "style_percent", "learn_first"}
    r = conn.post("/study/options", {"maintenance_percent": 20, "learn_first": False})
    assert r.status_code == 200 and r.json() | {"style_percent": None} == {
        "maintenance_percent": 20,
        "style_percent": None,
        "learn_first": False,
    }
    web = owner_api.get("/settings/study").json()
    assert web["maintenance_percent"] == 20 and web["learn_first"] is False
    (changed,) = _audits("study.settings_changed")
    assert changed.details["via"] == "connector" and changed.details["learn_first"] == {"from": True, "to": False}
    assert conn.post("/study/options", {"maintenance_percent": 60}).status_code == 422
    assert conn.post("/study/options", {"weekly_minutes": [30] * 7}).status_code == 422


def test_cheat_sheet_options_change_only_what_is_sent(owner_api: Api, conn: ConnectorApi) -> None:
    course = owner_api.post("/courses", {"title": "Biology"}).json()["id"]
    target = conn.post(
        "/targets",
        {
            "course_id": course,
            "kind": "kolokvij",
            "name": "1. kolokvij",
            "due_date": in_days(30),
            "scope_description": "Everything",
            "scope": [],
        },
    ).json()["id"]
    assert owner_api.put(f"/targets/{target}/cheat-sheet/options", {"length": "one", "columns": 1}).status_code == 200
    r = conn.post(f"/targets/{target}/cheat-sheet/options", {"columns": 3, "include": {"mistakes": True}})
    assert r.status_code == 200, r.text
    options = r.json()["options"]
    assert options["length"] == "one" and options["columns"] == 3  # the learner's length stays
    assert options["include"]["mistakes"] is True and options["include"]["key_points"] is True
    assert conn.post(f"/targets/{target}/cheat-sheet/options", {"columns": 4}).status_code == 422
    assert conn.post(f"/targets/{uuid.uuid4()}/cheat-sheet/options", {"columns": 2}).status_code == 404


def test_a_file_is_processed_again_and_a_transcript_linked(owner_api: Api, conn: ConnectorApi) -> None:
    audio = _recording(owner_api)
    course = owner_api.get(f"/sources/{audio}").json()["course_id"]
    vtt = owner_api.upload(course, "lecture.vtt", VTT).json()["id"]
    run_pending()
    linked = conn.post(f"/sources/{audio}/update", {"action": "link_transcript", "transcript_source_id": vtt})
    assert linked.status_code == 200, linked.text
    assert linked.json()["transcript_source_id"] == vtt
    assert [c["text"] for c in owner_api.get(f"/sources/{audio}/transcript").json()["cues"]] == ["Cells divide."]
    missing = conn.post(f"/sources/{audio}/update", {"action": "link_transcript"})
    assert missing.status_code == 422 and missing.json()["code"] == "transcript_required"
    unlinked = conn.post(f"/sources/{audio}/update", {"action": "unlink_transcript"}).json()
    assert unlinked["transcript_source_id"] is None

    again = conn.post(f"/sources/{vtt}/update", {"action": "reprocess"})
    assert again.status_code == 200 and again.json()["parse_state"] == "pending"
    busy = conn.post(f"/sources/{vtt}/update", {"action": "reprocess"})
    assert busy.status_code == 409 and busy.json()["code"] == "extraction_in_progress"
    run_pending()
    assert owner_api.get(f"/sources/{vtt}").json()["parse_state"] == "ready"
    other = _other()
    theirs = other.post("/courses", {"title": "Theirs"}).json()["id"]
    foreign = other.upload(theirs, "notes.vtt", VTT).json()["id"]
    assert conn.post(f"/sources/{foreign}/update", {"action": "reprocess"}).status_code == 404
    cross = conn.post(f"/sources/{audio}/update", {"action": "link_transcript", "transcript_source_id": foreign})
    assert cross.status_code in (404, 422)
