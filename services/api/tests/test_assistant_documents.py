"""Documents an assistant wrote in a chat (F3, 2026-12-04): kept only when the learner asks, as material labelled as
written by the assistant, never as the learner's own note."""

from __future__ import annotations

from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.models import AuditEvent, Note

from .conftest import Api, ConnectorApi
from .test_planning_and_simulations import course_with_concepts

TABLE = "## Ports\n\n| Port | Service |\n| --- | --- |\n| 22 | SSH |\n"


def test_the_assistant_keeps_its_document_labelled_as_its_own(owner_api: Api, conn: ConnectorApi) -> None:
    course, _ = course_with_concepts(owner_api, conn, ["Port scanning"])
    body = {"course_id": course, "title": "Ports / services", "text": TABLE, "written_by_assistant": True}
    r = conn.post("/sources/text", body)
    assert r.status_code == 201, r.text
    source = r.json()
    assert source["origin"] == "assistant" and source["filename"] == "From your assistant - Ports - services.md"
    run_pending()
    sections = owner_api.get(f"/sources/{source['id']}/sections").json()["sections"]
    text = " ".join(s["text"] for s in sections)
    assert "Written by your assistant in the chat, not your own notes or course material." in text
    assert "SSH" in text
    with new_session() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "source.assistant_document_added"))
        assert event is not None and event.details == {"characters": len(TABLE)}
        assert db.scalar(select(Note).where(Note.title == "Ports / services")) is None  # not the learner's note


def test_keep_in_library_from_the_app_and_pasted_text_stay_as_before(owner_api: Api, conn: ConnectorApi) -> None:
    course, _ = course_with_concepts(owner_api, conn, ["Port scanning"])
    kept = owner_api.post(
        "/sources/text", {"course_id": course, "title": "Ports", "text": TABLE, "written_by_assistant": True}
    )
    assert kept.status_code == 201 and kept.json()["origin"] == "assistant"
    pasted = owner_api.post("/sources/text", {"course_id": course, "title": "Ports", "text": TABLE})
    assert pasted.status_code == 201 and pasted.json()["origin"] == "paste" and pasted.json()["filename"] == "Ports.md"
