"""Removing for good, the space allowance and deleting an account (ADR-016 §2 and §3, 2026-12-07).

Deleting stays reversible for 30 days (Recently deleted); then, or at once with *Delete now* (the learner types
``delete``), everything that hangs on the item goes with it, by the database's own references. Files take part of
one allowance per learner; over it only new uploads, imports and transcriptions are refused. An account is deleted by
its learner (typed sign-in name) or by the operator, and removed by the worker within minutes."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.ingest.storage import blob_path
from recallspring_api.main import create_app
from recallspring_api.models import (
    Attempt,
    AuditEvent,
    AuthSession,
    Concept,
    ConnectorToken,
    Course,
    IdempotencyRecord,
    Question,
    Source,
    User,
)
from recallspring_api.services import purge, space

from .conftest import PASSWORD, SUSPEND, Api, FrozenClock, make_user, run_pending

TEXT = b"# Glycolysis\n\nGlucose is split into two pyruvate molecules in the cytoplasm.\n"


def _upload(api: Api, course_id: str, name: str = "lecture.md", content: bytes = TEXT) -> dict[str, Any]:
    r = api.upload(course_id, name, content)
    assert r.status_code == 201, r.text
    run_pending()
    return r.json()


def _course(api: Api, title: str = "Biology 101") -> str:
    return api.post("/courses", {"title": title}).json()["id"]


def _delete_course(api: Api, course_id: str, title: str) -> None:
    r = api.client.request(
        "DELETE", f"/api/v1/courses/{course_id}", json={"confirm_title": title}, headers=api.headers()
    )
    assert r.status_code == 200, r.text


def _confirm(api: Api) -> None:
    assert api.post("/auth/confirm", {"password": PASSWORD}).status_code == 200


def _learner(name: str = "marko") -> tuple[Api, User]:
    user = make_user(name)
    api = Api(TestClient(create_app()))
    assert api.login(name).status_code == 200
    return api, user


def _count(model: Any, *where: Any) -> int:
    with new_session() as db:
        return int(db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


# ---------------------------------------------------------------- Delete now


def test_delete_now_removes_a_course_with_everything_in_it(owner_api: Api) -> None:
    made = owner_api.course_with_question()
    assert owner_api.answer(made["question_id"]).status_code == 201
    _delete_course(owner_api, made["course_id"], "Biology 101")
    listed = owner_api.get("/deleted").json()
    assert [i["type"] for i in listed["items"]] == ["course"]
    assert "backup_days" in listed

    wrong = owner_api.post("/deleted/purge", {"confirm": "yes", "all": True})
    assert wrong.status_code == 422 and wrong.json()["code"] == "confirm_mismatch"
    neither = owner_api.post("/deleted/purge", {"confirm": "delete"})
    assert neither.status_code == 422

    r = owner_api.post("/deleted/purge", {"confirm": "Delete", "items": [{"type": "course", "id": made["course_id"]}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == 1 and body["rows"] > 5 and body["deleted"]["items"] == []
    course_id = uuid.UUID(made["course_id"])
    assert _count(Course, Course.id == course_id) == 0
    assert _count(Concept, Concept.course_id == course_id) == 0
    assert _count(Question, Question.course_id == course_id) == 0
    assert _count(Attempt) == 0
    assert _count(Source, Source.course_id == course_id) == 0
    with new_session() as db:
        kept = db.scalars(select(AuditEvent).where(AuditEvent.target_id == course_id)).all()
        purged = db.scalar(select(AuditEvent).where(AuditEvent.action == "deleted.purged"))
        assert purged is not None and purged.details["kind"] == "course"
        assert kept and all(e.details == {} for e in kept)  # kind and time stay, content goes
        assert db.scalar(select(func.count()).select_from(IdempotencyRecord)) == 0


def test_delete_now_only_takes_what_is_in_recently_deleted(owner_api: Api) -> None:
    course = _course(owner_api)
    r = owner_api.post("/deleted/purge", {"confirm": "delete", "items": [{"type": "course", "id": course}]})
    assert r.status_code == 404
    other, _ = _learner()
    theirs = _course(other, "Their course")
    _delete_course(other, theirs, "Their course")
    r = owner_api.post("/deleted/purge", {"confirm": "delete", "items": [{"type": "course", "id": theirs}]})
    assert r.status_code == 404  # someone else's deleted course
    assert _count(Course, Course.id == uuid.UUID(theirs)) == 1


def test_a_file_waits_in_recently_deleted_comes_back_and_goes_for_good(owner_api: Api) -> None:
    course = _course(owner_api)
    source = _upload(owner_api, course)
    with new_session() as db:
        row = db.get(Source, uuid.UUID(source["id"]))
        assert row is not None
        blob = blob_path(row.storage_key)
    assert blob.exists()

    assert owner_api.post("/sources/delete", {"source_ids": [source["id"]]}).status_code == 200
    items = owner_api.get("/deleted").json()["items"]
    assert [(i["type"], i["title"]) for i in items] == [("file", "lecture.md")]
    assert items[0]["bytes"] == len(TEXT)
    assert owner_api.get("/settings/space").json()["kinds"]["deleted"] == len(TEXT)

    assert owner_api.post(f"/sources/{source['id']}/restore").status_code == 200
    assert owner_api.get("/deleted").json()["items"] == []
    assert owner_api.get("/settings/space").json()["kinds"]["library"] == len(TEXT)

    assert owner_api.post("/sources/delete", {"source_ids": [source["id"]]}).status_code == 200
    r = owner_api.post("/deleted/purge", {"confirm": "delete", "items": [{"type": "file", "id": source["id"]}]})
    assert r.status_code == 200, r.text
    assert r.json()["freed_bytes"] == len(TEXT)
    assert not blob.exists()
    assert _count(Source) == 0
    assert _count(Course, Course.id == uuid.UUID(course)) == 1  # the course stays


def test_a_stored_file_another_copy_still_uses_stays_on_disk(owner_api: Api) -> None:
    first, second = _course(owner_api, "One"), _course(owner_api, "Two")
    a = _upload(owner_api, first)
    b = _upload(owner_api, second)
    with new_session() as db:
        rows = db.scalars(select(Source).where(Source.id.in_([uuid.UUID(a["id"]), uuid.UUID(b["id"])]))).all()
        keys = {r.storage_key for r in rows}
    assert len(keys) == 1  # identical files of one learner are stored once
    owner_api.post("/sources/delete", {"source_ids": [a["id"]]})
    assert owner_api.get("/deleted").json()["items"][0]["bytes"] == 0  # nothing to free: the other copy keeps it
    owner_api.post("/deleted/purge", {"confirm": "delete", "all": True})
    assert blob_path(next(iter(keys))).exists()


def test_the_worker_removes_what_was_deleted_more_than_30_days_ago(owner_api: Api, frozen: FrozenClock) -> None:
    course = _course(owner_api)
    old = _upload(owner_api, course, "old.md")
    recent = _upload(owner_api, course, "recent.md", TEXT + b"\nMore.\n")
    owner_api.post("/sources/delete", {"source_ids": [old["id"]]})
    frozen.advance(days=20)
    owner_api.post("/sources/delete", {"source_ids": [recent["id"]]})
    frozen.advance(days=11)
    done = purge.run_due()
    assert done["rows"] >= 1
    with new_session() as db:
        left = set(db.scalars(select(Source.filename)))
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "deleted.expired")) is not None
    assert left == {"recent.md"}
    assert purge.run_due()["rows"] == 0  # safe to run again


def test_old_write_replays_are_removed_after_a_day(owner_api: Api) -> None:
    _course(owner_api)
    _course(owner_api, "Chemistry")
    with new_session() as db:
        first = db.scalars(select(IdempotencyRecord).order_by(IdempotencyRecord.created_at)).first()
        assert first is not None
        first.created_at = first.created_at - timedelta(hours=25)  # stored with the database's time
        db.commit()
    assert purge.run_due()["replays"] == 1
    assert _count(IdempotencyRecord) == 1


# ---------------------------------------------------------------- space


def test_an_upload_over_the_allowance_is_refused_with_what_to_do(
    owner_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "learner_storage_bytes", len(TEXT) + 20)
    course = _course(owner_api)
    first = _upload(owner_api, course)
    r = owner_api.upload(course, "second.md", TEXT + b"\nAnother page.\n")
    assert r.status_code == 413 and r.json()["code"] == "space_full"
    assert "Studying, reviews and grading go on" in r.json()["message"]
    owner_api.post("/sources/delete", {"source_ids": [first["id"]]})
    r = owner_api.upload(course, "second.md", TEXT + b"\nAnother page.\n")
    assert r.status_code == 413 and "Recently deleted" in r.json()["message"]
    owner_api.post("/deleted/purge", {"confirm": "delete", "all": True})
    assert owner_api.upload(course, "second.md", TEXT + b"\nAnother page.\n").status_code == 201


def test_two_uploads_at_once_cannot_go_over_the_allowance_together(
    owner_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-17: each upload alone fits, both together do not. They arrive at the same moment; the
    second waits for the first to be saved and is refused, instead of both seeing room."""
    settings = get_settings()
    monkeypatch.setattr(settings, "learner_storage_bytes", len(TEXT) + 40)
    course = _course(owner_api)
    measured = space.usage

    def slow_usage(db: Any, user: Any) -> dict[str, Any]:
        u = measured(db, user)
        time.sleep(0.4)  # both requests are past the measurement before either saves, if nothing makes them wait
        return u

    monkeypatch.setattr(space, "usage", slow_usage)
    clients = [owner_api, Api(TestClient(create_app()))]
    assert clients[1].login("owner").status_code == 200

    def send(n: int) -> int:
        return clients[n].upload(course, f"part{n}.md", TEXT + f"\nPart {n}.\n".encode()).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(send, [0, 1]))
    assert codes == [201, 413]
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(Source).where(Source.deleted_at.is_(None))) == 1


def test_the_allowance_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "learner_storage_bytes", None)
    monkeypatch.setattr(settings, "deployment", "cloud")
    assert space.allowance() == 200 * 1024**2
    monkeypatch.setattr(settings, "deployment", "self_hosted")
    assert space.allowance() == settings.max_library_bytes
    assert space.megabytes(58 * 1024**2) == "58 MB" and space.megabytes(2 * 1024**3) == "2 GB"


def test_your_space_counts_each_kind(owner_api: Api) -> None:
    _upload(owner_api, _course(owner_api))
    view = owner_api.get("/settings/space").json()
    assert set(view["kinds"]) == {"library", "deleted", "imports", "exports", "derived"}
    assert view["used_bytes"] == sum(view["kinds"].values()) and view["kinds"]["library"] == len(TEXT)
    assert view["allowance_bytes"] == space.allowance()


# ---------------------------------------------------------------- deleting an account


def test_a_learner_deletes_their_account_and_the_worker_removes_everything(owner_api: Api) -> None:
    api, user = _learner()
    assert (
        owner_api.post(f"/server/accounts/{user.id}/suspend", SUSPEND).status_code == 200
    )  # the operator's own entries
    assert owner_api.post(f"/server/accounts/{user.id}/resume").status_code == 200
    assert api.login("marko").status_code == 200
    source = _upload(api, _course(api, "Mine"))
    made = api.course_with_question()  # concepts, questions, attempts, grades, reviews: every table that hangs on it
    assert api.answer(made["question_id"]).status_code == 201
    run_pending()
    token = api.post("/settings/connector/tokens", {"label": "Claude"}).json()["token"]
    with new_session() as db:
        row = db.get(Source, uuid.UUID(source["id"]))
        assert row is not None
        blob = blob_path(row.storage_key)

    not_confirmed = api.post("/settings/account/delete", {"username": "marko"})
    assert not_confirmed.status_code == 403 and not_confirmed.json()["code"] == "confirm_required"
    _confirm(api)
    wrong = api.post("/settings/account/delete", {"username": "mark"})
    assert wrong.status_code == 422 and wrong.json()["code"] == "confirm_mismatch"
    assert api.post("/settings/account/delete", {"username": " MARKO "}).status_code == 204

    assert api.get("/auth/session").status_code == 401
    assert Api(TestClient(create_app())).login("marko").status_code == 401
    bearer = TestClient(create_app()).get("/api/v1/connector/courses", headers={"Authorization": f"Bearer {token}"})
    assert bearer.status_code == 401
    assert "marko" not in {a["username"] for a in owner_api.get("/server/accounts").json()["items"]}

    done = purge.run_due()
    assert done["accounts"] == 1
    assert _count(User, User.id == user.id) == 0
    assert _count(Source) == 0 and _count(Course) == 0 and _count(Attempt) == 0 and _count(Concept) == 0
    assert _count(AuthSession, AuthSession.user_id == user.id) == 0
    assert _count(ConnectorToken, ConnectorToken.user_id == user.id) == 0
    assert not blob.exists() and not (get_settings().storage_dir / str(user.id)).exists()
    with new_session() as db:  # kind and time only (2026-12-17): no entry names the removed account any more
        removed = db.scalar(select(AuditEvent).where(AuditEvent.action == "account.removed"))
        assert removed is not None and removed.target_id is None and removed.details == {}
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.target_id == user.id)) == 0
        operator_actions = AuditEvent.action.in_(["account.suspended", "account.resumed"])
        by_operator = db.scalars(select(AuditEvent).where(operator_actions))
        assert [(e.target_id, e.details) for e in by_operator] == [(None, {}), (None, {})]
    assert owner_api.get("/auth/session").status_code == 200  # nobody else is touched
    make_user("marko")  # the name is free again


def test_the_only_operator_cannot_delete_their_own_account(owner_api: Api) -> None:
    _confirm(owner_api)
    r = owner_api.post("/settings/account/delete", {"username": "owner"})
    assert r.status_code == 409 and r.json()["code"] == "operator_account"


def test_the_operator_deletes_a_learners_account(owner_api: Api) -> None:
    api, user = _learner()
    path = f"/server/accounts/{user.id}/delete"
    not_confirmed = owner_api.post(path, {"username": "marko", "why": "asked"})
    assert not_confirmed.status_code == 403 and not_confirmed.json()["code"] == "confirm_required"
    _confirm(owner_api)
    assert owner_api.post(path, {"username": "someone", "why": "asked"}).json()["code"] == "confirm_mismatch"
    assert (
        api.post(f"/server/accounts/{user.id}/delete", {"username": "marko", "why": "asked"}).status_code == 403
    )  # not an operator
    assert owner_api.post(path, {"username": "Marko", "why": "asked"}).status_code == 204
    assert api.get("/auth/session").status_code == 401
    assert owner_api.post(path, {"username": "marko", "why": "asked"}).status_code == 404  # already on its way out
    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "owner"))
        assert owner is not None
    own = owner_api.post(f"/server/accounts/{owner.id}/delete", {"username": "owner", "why": "asked"})
    assert own.status_code == 409
    purge.run_due()
    assert _count(User) == 1


def test_imports_are_refused_over_the_allowance(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "learner_storage_bytes", 10)
    for path in ("/api/v1/imports/anki", "/api/v1/imports/chatgpt"):
        r = owner_api.client.post(
            path, files={"file": ("deck.apkg", b"x" * 400, "application/octet-stream")}, headers=owner_api.headers()
        )
        assert r.status_code == 413 and r.json()["code"] == "space_full", (path, r.text)


def test_backups_say_how_long_they_keep_a_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    from recallspring_api import backup

    settings = get_settings()
    monkeypatch.setattr(settings, "backup_enabled", False)
    assert backup.retention_days() is None
    monkeypatch.setattr(settings, "backup_enabled", True)
    monkeypatch.setattr(settings, "backup_keep_daily", 7)
    monkeypatch.setattr(settings, "backup_keep_weekly", 4)
    monkeypatch.setattr(backup, "schedule", lambda: {"every": "days", "days": 1})
    assert backup.retention_days() == 28
