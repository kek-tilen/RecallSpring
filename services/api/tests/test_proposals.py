"""Changes an assistant proposes and only the learner confirms (2026-12-06): nothing changes on the proposal; the
click checks every item again (stale: nothing done); the app's own logic does the change; undo for 30 days; deleting a
course needs its name; never another learner's things."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent

from .conftest import Api, ConnectorApi, FrozenClock, make_user
from .test_facts import _course_with_sections


def _audits(action: str) -> list[AuditEvent]:
    with new_session() as db:
        return list(db.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def _files(api: Api, course: str, *names: str) -> list[str]:
    ids = [api.paste(course, f"# {n}\n\nText of {n}.\n", title=n).json()["id"] for n in names]
    run_pending()
    return ids


def _source(api: Api, sid: str) -> dict[str, Any]:
    return api.get(f"/sources/{sid}").json()


def _target(conn: ConnectorApi, course: str, name: str, notes: str | None = None, day: str = "2026-12-20") -> str:
    body = {
        "course_id": course,
        "kind": "kolokvij",
        "name": name,
        "due_date": day,
        "scope_description": f"Scope of {name}",
        "scope": [],
        **({"notes": notes} if notes else {}),
    }
    r = conn.post("/targets", body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_files_move_only_when_the_learner_confirms_and_can_be_moved_back(owner_api: Api, conn: ConnectorApi) -> None:
    course = owner_api.post("/courses", {"title": "Networks"}).json()["id"]
    a, b = _files(owner_api, course, "Routing", "OSPF")
    r = conn.post("/proposals", {"kind": "move_files", "ids": [a, b], "folder": "Lectures / Week 3"})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["state"] == "waiting" and p["title"] == "Move 2 files in Networks" and p["confirm_label"] == "Move 2 files"
    assert p["params"]["to"] == "Lectures / Week 3" and "was" not in p["items"][0]
    assert _source(owner_api, a)["folder"] is None  # nothing changed yet
    assert [w["id"] for w in owner_api.get("/proposals").json()] == [p["id"]]  # waits on Today

    done = conn.post(f"/proposals/{p['id']}/confirm", {})
    assert done.status_code == 200 and done.json()["state"] == "done" and done.json()["can_undo"] is True
    assert _source(owner_api, a)["folder"] == "Lectures / Week 3" == _source(owner_api, b)["folder"]
    assert owner_api.get("/proposals").json() == []
    (confirmed,) = _audits("proposal.confirmed")
    assert confirmed.details["kind"] == "move_files" and confirmed.details["by"].startswith("Claude")
    again = conn.post(f"/proposals/{p['id']}/confirm", {})
    assert again.status_code == 409 and again.json()["code"] == "proposal_done"

    assert [r["id"] for r in owner_api.get("/proposals/recent").json()] == [p["id"]]  # History: undo for 30 days
    undone = conn.post(f"/proposals/{p['id']}/undo").json()
    assert undone["state"] == "undone" and _source(owner_api, a)["folder"] is None
    assert owner_api.get("/proposals/recent").json() == []


def test_a_change_made_in_between_makes_the_proposal_stale(owner_api: Api, conn: ConnectorApi) -> None:
    course = owner_api.post("/courses", {"title": "Biology"}).json()["id"]
    a, b = _files(owner_api, course, "Old paper 1", "Old paper 2")
    p = conn.post("/proposals", {"kind": "archive_files", "ids": [a, b]}).json()
    assert owner_api.post("/sources/archive", {"source_ids": [b], "archived": True}).status_code == 200
    stale = owner_api.post(f"/proposals/{p['id']}/confirm", {}).json()  # the app's Today card
    assert stale["state"] == "stale" and stale["changed"] == ["Old paper 2.md"]
    assert _source(owner_api, a)["archived"] is False  # all or nothing
    assert conn.post("/proposals", {"kind": "archive_files", "ids": [b]}).json()["code"] == "already_archived"


def test_deleting_a_course_needs_its_name_and_is_undone_by_restoring(owner_api: Api, conn: ConnectorApi) -> None:
    course = owner_api.post("/courses", {"title": "Physics"}).json()["id"]
    _files(owner_api, course, "Mechanics")
    p = conn.post("/proposals", {"kind": "delete_course", "ids": [course]}).json()
    assert p["danger"] is True and p["type_to_confirm"] == "Physics" and p["items"][0]["counts"]["materials"] == 1
    wrong = conn.post(f"/proposals/{p['id']}/confirm", {"confirm_title": "physics"})
    assert wrong.status_code == 422 and wrong.json()["code"] == "confirm_title_mismatch"
    assert conn.get(f"/proposals/{p['id']}").json()["state"] == "waiting"
    assert conn.post(f"/proposals/{p['id']}/confirm", {"confirm_title": "Physics"}).json()["state"] == "done"
    assert owner_api.get(f"/courses/{course}").status_code == 404
    conn.post(f"/proposals/{p['id']}/undo")
    assert owner_api.get(f"/courses/{course}").json()["title"] == "Physics"


def test_two_exam_entries_are_merged_and_taken_apart_again(owner_api: Api, conn: ConnectorApi) -> None:
    course = owner_api.post("/courses", {"title": "Chemistry"}).json()["id"]
    keep = _target(conn, course, "1. kolokvij")
    dup = _target(conn, course, "Kolokvij 1", notes="Calculator allowed.", day="2026-12-21")
    p = conn.post("/proposals", {"kind": "merge_exams", "ids": [dup], "into_id": keep}).json()
    assert p["params"]["into"] == "1. kolokvij" and "into_was" not in p["params"]
    assert conn.post("/proposals", {"kind": "merge_exams", "ids": [dup]}).json()["code"] == "into_required"
    assert conn.post(f"/proposals/{p['id']}/confirm", {}).json()["state"] == "done"
    names = [t["name"] for t in owner_api.get("/targets").json() if t["course_id"] == course]
    assert names == ["1. kolokvij"]
    conn.post(f"/proposals/{p['id']}/undo")
    kept = [t for t in owner_api.get("/targets").json() if t["course_id"] == course]
    assert sorted(t["name"] for t in kept) == ["1. kolokvij", "Kolokvij 1"]
    assert all("Calculator" not in (t.get("notes") or "") for t in kept if t["name"] == "1. kolokvij")
    assert _audits("target.unmerged")


def test_facts_are_deleted_and_restored(owner_api: Api, conn: ConnectorApi) -> None:
    course, _, sections = _course_with_sections(owner_api, conn)
    facts = [{"prompt": f"Port of {n}?", "answer": str(p), "source_refs": [sections[0]]} for n, p in [("SSH", 22)]]
    (fact,) = [f["id"] for f in conn.post("/facts", {"course_id": course, "facts": facts}).json()["created"]]
    p = conn.post("/proposals", {"kind": "delete_facts", "ids": [fact]}).json()
    assert p["danger"] is True and p["confirm_label"] == "Delete 1 fact"
    conn.post(f"/proposals/{p['id']}/confirm", {})
    assert owner_api.get(f"/courses/{course}/facts").json()["summary"]["total"] == 0
    conn.post(f"/proposals/{p['id']}/undo")
    assert owner_api.get(f"/courses/{course}/facts").json()["summary"]["total"] == 1


def test_proposals_expire_and_can_be_declined(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    course = owner_api.post("/courses", {"title": "History"}).json()["id"]
    (a,) = _files(owner_api, course, "Notes")
    first = conn.post("/proposals", {"kind": "archive_files", "ids": [a]}).json()
    declined = conn.post(f"/proposals/{first['id']}/decline").json()
    assert declined["state"] == "declined" and _source(owner_api, a)["archived"] is False
    second = conn.post("/proposals", {"kind": "archive_course", "ids": [course]}).json()
    frozen.advance(hours=25)
    assert owner_api.get("/proposals").json() == []
    late = owner_api.post(f"/proposals/{second['id']}/confirm", {})
    assert late.status_code == 409 and late.json()["code"] == "proposal_expired"
    assert owner_api.get(f"/courses/{course}").json()["status"] == "active"


def test_only_the_learners_own_things_and_proposals(owner_api: Api, conn: ConnectorApi) -> None:
    make_user("other")
    other = Api(TestClient(create_app()))
    assert other.login("other").status_code == 200
    theirs = other.post("/courses", {"title": "Theirs"}).json()["id"]
    (their_file,) = _files(other, theirs, "Private")
    assert conn.post("/proposals", {"kind": "archive_files", "ids": [their_file]}).status_code == 404
    assert conn.post("/proposals", {"kind": "delete_course", "ids": [theirs]}).status_code == 404
    mine = owner_api.post("/courses", {"title": "Mine"}).json()["id"]
    p = conn.post("/proposals", {"kind": "archive_course", "ids": [mine]}).json()
    assert other.post(f"/proposals/{p['id']}/confirm", {}).status_code == 404
    assert other.get("/proposals").json() == []
    two = owner_api.post("/courses", {"title": "Two"}).json()["id"]
    mixed = conn.post("/proposals", {"kind": "archive_course", "ids": [mine, two]})
    assert mixed.status_code == 422 and mixed.json()["code"] == "one_at_a_time"
    assert conn.post("/proposals", {"kind": "purge", "ids": [mine]}).status_code == 422
    assert conn.post("/proposals", {"kind": "archive_course", "ids": [str(uuid.uuid4())]}).status_code == 404


def test_a_semester_is_archived_with_its_courses_and_undone_exactly(owner_api: Api, conn: ConnectorApi) -> None:
    """2026-12-21: the assistant proposes to archive a semester that is over; the click archives the group and its
    active courses; undo brings back exactly those, not a course archived on its own."""
    fac = owner_api.post("/groups", {"kind": "faculty", "name": "Engineering"}).json()
    sem = owner_api.post("/groups", {"kind": "semester", "name": "Winter 2026", "parent_id": fac["id"]}).json()
    a, b, c = (owner_api.post("/courses", {"title": t}).json()["id"] for t in ("Algorithms", "Databases", "Statistics"))
    for course in (a, b, c):
        assert owner_api.patch(f"/courses/{course}", {"group_id": sem["id"]}).status_code == 200
    assert owner_api.patch(f"/courses/{c}", {"archived": True}).json()["status"] == "archived"  # archived before

    listed = {x["title"]: x for x in conn.get("/courses").json()}
    assert listed["Algorithms"]["group_id"] == sem["id"]
    assert listed["Algorithms"]["semester"] == "Engineering › Winter 2026"

    p = conn.post("/proposals", {"kind": "archive_group", "ids": [sem["id"]]}).json()
    assert p["title"] == "Archive Engineering › Winter 2026 with its courses" and p["course_id"] is None
    assert p["confirm_label"] == "Archive"
    assert "2 courses inside go to the archive: Algorithms, Databases" in p["notes"][0]["text"]
    assert "courses" not in p["items"][0] and "count" not in p["items"][0]
    assert owner_api.get(f"/courses/{a}").json()["status"] == "active"  # nothing changed yet

    done = conn.post(f"/proposals/{p['id']}/confirm", {}).json()
    assert done["state"] == "done" and done["can_undo"] is True
    assert {owner_api.get(f"/courses/{x}").json()["status"] for x in (a, b, c)} == {"archived"}
    assert next(g for g in owner_api.get("/groups").json() if g["id"] == sem["id"])["status"] == "archived"
    assert _audits("group.archived")[-1].details["via"] == "proposal"

    assert conn.post(f"/proposals/{p['id']}/undo").json()["state"] == "undone"
    assert owner_api.get(f"/courses/{a}").json()["status"] == "active"
    assert owner_api.get(f"/courses/{b}").json()["status"] == "active"
    assert owner_api.get(f"/courses/{c}").json()["status"] == "archived"  # archived on its own: stays so
    assert next(g for g in owner_api.get("/groups").json() if g["id"] == sem["id"])["status"] == "active"


def test_a_group_proposal_goes_stale_and_interest_groups_are_left_alone(owner_api: Api, conn: ConnectorApi) -> None:
    sem = owner_api.post("/groups", {"kind": "semester", "name": "Summer 2026"}).json()
    a = owner_api.post("/courses", {"title": "Compilers"}).json()["id"]
    owner_api.patch(f"/courses/{a}", {"group_id": sem["id"]})
    p = conn.post("/proposals", {"kind": "archive_group", "ids": [sem["id"]]}).json()
    late = owner_api.post("/courses", {"title": "Networks"}).json()["id"]
    owner_api.patch(f"/courses/{late}", {"group_id": sem["id"]})  # one more course since the proposal
    stale = owner_api.post(f"/proposals/{p['id']}/confirm", {}).json()
    assert stale["state"] == "stale" and stale["changed"] == ["Summer 2026"]
    assert owner_api.get(f"/courses/{a}").json()["status"] == "active"

    again = conn.post("/proposals", {"kind": "unarchive_group", "ids": [sem["id"]]})
    assert again.status_code == 409 and again.json()["code"] == "nothing_to_change"
    hobby = owner_api.post("/groups", {"kind": "interest", "name": "Programming"}).json()
    refused = conn.post("/proposals", {"kind": "archive_group", "ids": [hobby["id"]]})
    assert refused.status_code == 422 and refused.json()["code"] == "interest_group"
    two = conn.post("/proposals", {"kind": "archive_group", "ids": [sem["id"], hobby["id"]]})
    assert two.status_code == 422 and two.json()["code"] == "one_at_a_time"


def test_another_learners_group_is_not_found(owner_api: Api, conn: ConnectorApi) -> None:
    make_user("eva")
    other = Api(TestClient(create_app()))
    assert other.login("eva").status_code == 200
    theirs = other.post("/groups", {"kind": "semester", "name": "Hers"}).json()["id"]
    assert conn.post("/proposals", {"kind": "archive_group", "ids": [theirs]}).status_code == 404
