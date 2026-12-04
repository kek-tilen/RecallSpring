"""Interest groups (2026-12-04): one level of groups the learner names, holding only personal interests."""

from __future__ import annotations

from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.models import AuditEvent

from .conftest import Api, ConnectorApi, FrozenClock
from .test_interests import interest
from .test_planning_and_simulations import course_with_concepts


def test_interests_go_into_groups_and_courses_do_not(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    rust = interest(conn, "Rust", ["Ownership"])
    course, _ = course_with_concepts(owner_api, conn, ["Nmap"], title="Omrezja")
    programming = owner_api.post("/groups", {"kind": "interest", "name": "Programming"})
    assert programming.status_code == 201, programming.text
    group = programming.json()

    filed = owner_api.patch(f"/courses/{rust}", {"group_id": group["id"]})
    assert filed.status_code == 200 and filed.json()["group_id"] == group["id"], filed.text
    wrong = owner_api.patch(f"/courses/{course}", {"group_id": group["id"]})
    assert wrong.status_code == 422 and wrong.json()["code"] == "course_in_interest_group"

    semester = owner_api.post("/groups", {"kind": "semester", "name": "5. semester"}).json()
    assert owner_api.patch(f"/courses/{rust}", {"group_id": semester["id"]}).json()["code"] == "interest_not_filed"

    # One level only: no parent, no groups inside, and a group of interests stays one.
    nested = owner_api.post("/groups", {"kind": "interest", "name": "Systems", "parent_id": semester["id"]})
    assert nested.status_code == 422 and nested.json()["code"] == "invalid_parent"
    inside = owner_api.post("/groups", {"kind": "semester", "name": "x", "parent_id": group["id"]})
    assert inside.status_code == 422 and inside.json()["code"] == "invalid_parent"
    assert owner_api.patch(f"/groups/{group['id']}", {"kind": "semester"}).json()["code"] == "invalid_kind"
    assert owner_api.patch(f"/groups/{group['id']}", {"parent_id": semester["id"]}).status_code == 422
    assert owner_api.patch(f"/groups/{group['id']}", {"name": "Code", "position": 2}).json()["name"] == "Code"

    # Turning the interest into a course takes it out of its interest group.
    assert owner_api.patch(f"/courses/{rust}", {"kind": "course"}).json()["group_id"] is None


def test_deleting_an_interest_group_keeps_its_interests(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    rust = interest(conn, "Rust", ["Ownership"])
    group = owner_api.post("/groups", {"kind": "interest", "name": "Programming"}).json()
    owner_api.patch(f"/courses/{rust}", {"group_id": group["id"]})
    semester = owner_api.post("/groups", {"kind": "semester", "name": "5. semester"}).json()

    def delete(group_id: str) -> object:
        return owner_api.client.delete(f"/api/v1/groups/{group_id}", headers=owner_api.headers())

    refused = delete(semester["id"])
    assert refused.status_code == 422 and refused.json()["code"] == "group_not_deletable"
    done = delete(group["id"])
    assert done.status_code == 200 and done.json()["interests_ungrouped"] == 1, done.text
    assert [g["id"] for g in owner_api.get("/groups").json()] == [semester["id"]]
    course = next(c for c in owner_api.get("/courses").json() if c["id"] == rust)
    assert course["kind"] == "interest" and course.get("deleted_at") is None
    with new_session() as db:
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "group.deleted"))
        assert event is not None and event.details["interests_ungrouped"] == [rust]


def test_the_assistant_puts_interests_in_a_group_by_name(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    rust = interest(conn, "Rust", ["Ownership"])
    go = interest(conn, "Go", ["Goroutines"])
    first = conn.post("/courses/organise", {"course_ids": [rust], "interest_group": "Programming"})
    assert first.status_code == 200 and first.json()["created"] == [{"kind": "interest", "name": "Programming"}]
    again = conn.post("/courses/organise", {"course_ids": [go], "interest_group": "programming"})
    assert again.status_code == 200 and again.json()["created"] == [], again.text
    groups = [g for g in owner_api.get("/groups").json() if g["kind"] == "interest"]
    assert len(groups) == 1 and groups[0]["courses"] == 2

    listed = {c["title"]: c for c in conn.get("/courses").json()}
    assert listed["Rust"]["interest_group"] == "Programming" and listed["Rust"]["semester"] is None

    course, _ = course_with_concepts(owner_api, conn, ["Nmap"], title="Omrezja")
    refused = conn.post("/courses/organise", {"course_ids": [course], "interest_group": "Programming"})
    assert refused.status_code == 422 and refused.json()["code"] == "course_in_interest_group"
    both = conn.post("/courses/organise", {"course_ids": [rust], "interest_group": "X", "semester": "Y"})
    assert both.status_code == 422
