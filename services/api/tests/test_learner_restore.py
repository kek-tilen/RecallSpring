"""Restore one learner from a backup (2026-12-08): the learner asks, the operator runs ``restore-learner``. Only what
is missing comes back, only that learner's, never what they removed with Delete now unless they said so and the
operator allows it; review dates are worked out again; the request is done and the learner sees it in History."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from recallspring_api import backup
from recallspring_api.cli import main as cli
from recallspring_api.db import new_session
from recallspring_api.ingest.storage import blob_path
from recallspring_api.main import create_app
from recallspring_api.models import Attempt, ConnectorToken, Course, Note, RestoreRequest, ReviewState, Source, User
from recallspring_api.services import learner_restore as lr
from recallspring_api.services import purge, removed

from .conftest import Api, ConnectorApi, FrozenClock, make_user, run_pending
from .test_backup import needs_pg_dump
from .test_backup_encryption import _turn_on, backups  # noqa: F401 - the fixture

NOTE = "Glycolysis in my own words: glucose to two pyruvate."


def _learner() -> tuple[Api, uuid.UUID]:
    user = make_user("marko")
    api = Api(TestClient(create_app()))
    assert api.login("marko").status_code == 200
    return api, user.id


def _study(api: Api) -> dict[str, str]:
    made = api.course_with_question()
    answered = api.answer(made["question_id"])
    assert answered.status_code == 201
    token = api.post("/settings/connector/tokens", {"label": "Codex"}).json()["token"]
    grade = {"status": "final", "grade": 3, "confidence": "high", "feedback": "Checked against the notes."}
    conn = ConnectorApi(TestClient(create_app()), token)
    assert conn.post(f"/attempts/{answered.json()['attempt_id']}/assessments", grade).status_code in (200, 201)
    note = {"course_id": made["course_id"], "client_note_id": str(uuid.uuid4()), "title": "Mine", "body": NOTE}
    assert api.post("/notes", note).status_code in (200, 201)
    assert (
        api.upload(made["course_id"], "slides.md", b"# Krebs\n\nThe cycle turns twice per glucose.\n").status_code
        == 201
    )
    run_pending()
    return made


def _delete_course(api: Api, course_id: str, title: str = "Biology 101") -> None:
    r = api.client.request(
        "DELETE", f"/api/v1/courses/{course_id}", json={"confirm_title": title}, headers=api.headers()
    )
    assert r.status_code == 200, r.text


def _ask(api: Api, **extra: Any) -> str:
    body = {"scope": "course", "course_name": "biology", "when": "end of November", **extra}
    r = api.post("/settings/restore-requests", body)
    assert r.status_code == 201, r.text
    return r.json()["open"]["id"]


def _count(model: Any, *where: Any) -> int:
    with new_session() as db:
        return int(db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def _blob(course_id: str) -> Path:
    with new_session() as db:
        key = db.scalar(select(Source.storage_key).where(Source.filename == "slides.md"))
    assert key is not None
    return blob_path(key)


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_an_expired_course_comes_back_from_an_encrypted_backup(
    owner_api: Api,
    frozen: FrozenClock,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = _turn_on(owner_api)
    api, user_id = _learner()
    made = _study(api)
    original = _blob(made["course_id"]).read_bytes()
    frozen.advance(hours=1)
    snapshot = backup.run("cli")["last"]["snapshot"]

    _delete_course(api, made["course_id"])
    frozen.advance(days=31)
    purge.run_due()  # removed for good after 30 days: "expired" on the list
    assert _count(Course) == 0 and not _blob_exists()
    request = _ask(api)
    assert api.post("/settings/restore-requests", {"scope": "everything"}).status_code == 409  # one at a time

    # Without the key the encrypted backup stays closed.
    assert cli(["restore-learner", "--request", request[:8]]) == 1
    assert "key_needed" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin", _Stdin(f"# key\n{key['identity']}\n"))
    assert cli(["restore-learner", "--request", request[:8], "--identity", "-"]) == 0
    out = capsys.readouterr().out
    assert snapshot in out and "Biology 101" in out and key["identity"] not in out

    monkeypatch.setattr("sys.stdin", _Stdin(key["identity"]))
    assert cli(["restore-learner", "--request", request[:8], "--from", snapshot, "--identity", "-"]) == 0
    out = capsys.readouterr().out
    assert "Dry run" in out and "1 notes" in out and "1 answers" in out
    assert _count(Course) == 0  # a dry run writes nothing

    monkeypatch.setattr("sys.stdin", _Stdin(key["identity"]))
    assert cli(["restore-learner", "--request", request[:8], "--from", snapshot, "--apply", "--identity", "-"]) == 0
    assert "Restored." in capsys.readouterr().out
    with new_session() as db:
        course = db.scalar(select(Course))
        assert course is not None and course.title == "Biology 101" and course.deleted_at is None
        assert course.user_id == user_id
        assert db.scalar(select(Note.body)) == NOTE
        assert db.scalar(select(func.count()).select_from(Attempt)) == 1
        assert db.scalar(select(func.count()).select_from(ReviewState)) >= 1  # worked out again
        row = db.scalar(select(RestoreRequest))
        assert row is not None and row.status == "done" and row.result["notes"] == 1
    assert _blob(made["course_id"]).read_bytes() == original  # the file, checked against its checksum

    mine = api.get("/settings/restore-requests").json()
    assert mine["open"] is None and mine["items"][0]["status"] == "done"
    history = api.get("/history").json()
    done = next(h for h in history if h["type"] == "restore.done")
    assert done["text"] == "Restored from a backup" and "“Biology 101”" in done["detail"]
    assert removed.apply() == {}  # what came back is not removed again at the next start
    assert not list((backup.get_settings().run_dir / "backup-work").iterdir())  # nothing decrypted is left


class _Stdin:
    def __init__(self, text: str) -> None:
        self.text = text

    def read(self, n: int = -1) -> str:
        return self.text


def _blob_exists() -> bool:
    with new_session() as db:
        return db.scalar(select(Source.id).where(Source.filename == "slides.md")) is not None


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_only_what_is_missing_comes_back_and_a_taken_name_is_kept(
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    api, _ = _learner()
    made = _study(api)
    snapshot = backup.run("cli")["last"]["snapshot"]
    with new_session() as db:  # changed since the backup: the restore must not undo it
        note = db.scalar(select(Note))
        assert note is not None
        note.body = "Rewritten after the backup."
        db.commit()
    other = api.post("/courses", {"title": "Chemistry"}).json()["id"]
    _delete_course(api, made["course_id"])
    r = api.post("/deleted/purge", {"confirm": "delete", "items": [{"type": "course", "id": made["course_id"]}]})
    assert r.status_code == 200
    assert api.post("/courses", {"title": "Biology 101"}).status_code in (200, 201)  # the name is taken again

    request = uuid.UUID(_ask(api))
    folder = lr.choose(snapshot)
    dry = lr.restore(request, folder, None)
    assert dry.skipped_on_purpose > 0 and not dry.restored  # removed with Delete now: kept out
    with pytest.raises(lr.RestoreError) as exc:
        lr.restore(request, folder, None, include_deleted_on_purpose=True)
    assert exc.value.code == "not_asked"  # the learner did not say so

    assert api.post(f"/settings/restore-requests/{request}/withdraw").status_code == 200
    request = uuid.UUID(_ask(api, deleted_on_purpose=True))
    done = lr.restore(request, folder, None, include_deleted_on_purpose=True, apply=True)
    assert done.course_title == "Biology 101 (restored)" and done.deleted_on_purpose_restored == 1
    with new_session() as db:
        titles = set(db.scalars(select(Course.title)))
        assert {"Biology 101", "Biology 101 (restored)", "Chemistry"} <= titles
        assert db.get(Course, uuid.UUID(other)) is not None
    assert _count(Note) == 1 and _count(Note, Note.body == NOTE) == 1  # the purged note is back as it was


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_nothing_of_another_learner_and_no_sign_ins_come_back(
    owner_api: Api,
    frozen: FrozenClock,
) -> None:
    api, user_id = _learner()
    _study(api)
    theirs = owner_api.course_with_question()["course_id"]
    token = api.post("/settings/connector/tokens", {"label": "Codex"}).json()["id"]
    snapshot = backup.run("cli")["last"]["snapshot"]
    api.post(f"/settings/connector/tokens/{token}/revoke")
    with new_session() as db:  # as if the learner's notes were lost (a bad bug); the account stays
        purge.execute(db, purge.plan(Note.__table__, Note.user_id == user_id))
        db.commit()
    owner_note = {"course_id": theirs, "client_note_id": str(uuid.uuid4()), "title": "Owner's", "body": "x"}
    assert owner_api.post("/notes", owner_note).status_code in (200, 201)

    request = uuid.UUID(_ask(api, scope="everything", course_name=None))
    done = lr.restore(request, lr.choose(snapshot), None, apply=True)
    assert done.restored.get("notes") == 1
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(Note).where(Note.user_id == user_id)) == 1
        owner = db.scalar(select(User).where(User.username == "owner"))
        assert owner is not None
        assert db.scalar(select(func.count()).select_from(Note).where(Note.user_id == owner.id)) == 1
        revoked = db.scalar(select(ConnectorToken.revoked_at).where(ConnectorToken.id == uuid.UUID(token)))
        assert revoked is not None  # a revoked token is never brought back to life
    assert "connector_tokens" not in done.restored and "auth_sessions" not in done.restored


def test_the_learner_asks_withdraws_and_the_operator_answers(owner_api: Api) -> None:
    api, _ = _learner()
    missing = api.post("/settings/restore-requests", {"scope": "course", "course_name": "  "})
    assert missing.status_code == 422 and missing.json()["code"] == "course_name_missing"
    first = _ask(api, note="The notes from week 5 matter most.")
    listed = owner_api.get("/server/restore-requests").json()
    assert listed["waiting"] == 1 and listed["items"][0]["username"] == "marko"
    assert listed["items"][0]["command"].startswith(f"recallspring restore-learner --request {first[:8]}")
    assert api.get("/server/restore-requests").status_code == 403  # the operator's only

    assert owner_api.post(f"/server/restore-requests/{first}/in-progress").status_code == 200
    started = api.post(f"/settings/restore-requests/{first}/withdraw")
    assert started.status_code == 409 and started.json()["code"] == "restore_request_started"
    no_note = owner_api.post(f"/server/restore-requests/{first}/not-possible", {"note": " "})
    assert no_note.status_code == 422
    why = "It was removed with Delete now on 20 Nov."
    assert owner_api.post(f"/server/restore-requests/{first}/not-possible", {"note": why}).status_code == 200
    mine = api.get("/settings/restore-requests").json()
    assert mine["open"] is None and mine["items"][0]["operator_note"] == why
    assert api.post(f"/settings/restore-requests/{first}/dismiss").status_code == 200
    assert api.get("/settings/restore-requests").json()["items"] == []

    second = _ask(api)
    assert api.post(f"/settings/restore-requests/{second}/withdraw").status_code == 200
    history = [h["type"] for h in api.get("/history").json()]
    assert "restore.requested" in history and "restore.withdrawn" in history


def test_closed_requests_go_after_30_days(owner_api: Api, frozen: FrozenClock) -> None:
    from recallspring_api.services import restore_requests

    api, _ = _learner()
    first = _ask(api)
    api.post(f"/settings/restore-requests/{first}/withdraw")
    frozen.advance(days=29)
    assert restore_requests.expire_closed() == 0
    frozen.advance(days=2)
    assert restore_requests.expire_closed() == 1
    assert json.dumps(api.get("/settings/restore-requests").json()["items"]) == "[]"


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_the_command_refuses_what_it_must_not_do(owner_api: Api, frozen: FrozenClock) -> None:
    api, _ = _learner()
    api.post("/courses", {"title": "Biology 101"})
    snapshot = backup.run("cli")["last"]["snapshot"]
    with pytest.raises(lr.RestoreError) as missing:
        lr.choose("20990101-000000")
    assert missing.value.code == "no_snapshot"

    request = uuid.UUID(_ask(api))
    theirs = uuid.UUID(owner_api.post("/courses", {"title": "Not marko's"}).json()["id"])
    with pytest.raises(lr.RestoreError) as other:
        lr.restore(request, lr.choose(snapshot), None, course_id=theirs)
    assert other.value.code == "course_not_in_backup"  # never another learner's course

    api.post(f"/settings/restore-requests/{request}/withdraw")
    with pytest.raises(lr.RestoreError) as closed:
        lr.restore(request, lr.choose(snapshot), None, apply=True)
    assert closed.value.code == "closed"
    assert not list((backup.get_settings().run_dir / "backup-work").iterdir())


def test_the_operator_lists_and_closes_requests_from_the_command_line(owner_api: Api, capsys: Any) -> None:
    api, _ = _learner()
    request = _ask(api, note="Week 5 matters most.")
    assert cli(["restore-requests"]) == 0
    out = capsys.readouterr().out
    assert request[:8] in out and "marko" in out and f"--request {request[:8]}" in out
    assert cli(["restore-requests", "close", request[:8]]) == 2  # never without telling the learner why
    capsys.readouterr()
    why = "That backup is older than 5 weeks."
    assert cli(["restore-requests", "close", request[:8], "--not-possible", why]) == 0
    assert api.get("/settings/restore-requests").json()["items"][0]["operator_note"] == why
    assert cli(["restore-requests", "close", request[:8], "--not-possible", why]) == 1  # already closed
