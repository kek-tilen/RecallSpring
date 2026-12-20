"""The export is complete (2026-12-20): every table of the database is either in it or left out with a reason, every
record of the learner that belongs in it is there, and nothing that must not leave is."""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
import zipfile
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, func, select
from sqlalchemy.dialects.postgresql import JSONB

from recallspring_api import clock
from recallspring_api.db import new_session
from recallspring_api.ingest.storage import blob_path
from recallspring_api.models import (
    AiChatFolder,
    AiConversation,
    AiMessage,
    Base,
    ConnectorToken,
    Export,
    MailMessage,
    NoteRevision,
    Source,
    User,
)
from recallspring_api.services import export_data, exports

from .conftest import Api, ConnectorApi, FrozenClock, run_pending
from .test_answer_timing import mcq
from .test_focus import block
from .test_isolation import SECRET, _id, _ok, _world, two  # noqa: F401 - `two` is a fixture
from .test_mail import _set_address, box  # noqa: F401 - `box` is a fixture

# Names that look like something that must not leave, and why these columns may.
LOOKS_SECRET = ("hash", "token", "secret", "key", "password", "credential", "sha256", "code")
FINE = {
    ("users", "password_changed_at"): "a date",
    ("sources", "sha256"): "the checksum of the learner's own file",
    ("sources", "transcript_sha256"): "a checksum",
    ("ai_messages", "error_code"): "what went wrong",
    ("ai_usage_ledger", "error_code"): "what went wrong",
    ("facts", "anki_key"): "which note of the learner's Anki deck a fact came from",
}


def made(api: Api, **body: Any) -> tuple[dict[str, Any], zipfile.ZipFile, dict[str, str]]:
    """Make an export; (its row, the ZIP, path without the top folder -> name in the ZIP)."""
    api.confirm()
    r = api.post("/exports", body)
    assert r.status_code == 202, r.text
    run_pending()
    current = api.get("/exports").json()["current"]
    assert current["state"] == "ready", current
    api.confirm()
    r = api.client.get(f"/api/v1/exports/{current['id']}/download")
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert zf.testzip() is None
    return current, zf, {n.split("/", 1)[1]: n for n in zf.namelist()}


def rows(zf: zipfile.ZipFile, names: dict[str, str], table: str) -> list[dict[str, Any]]:
    body = json.loads(zf.read(names[f"data/{table}.json"]))
    assert body["format"] == "recallspring-export/1" and body["table"] == table
    return body["rows"]


def sheet(zf: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(zf.read(name).decode("utf-8-sig"))))


def user_id(name: str = "owner") -> uuid.UUID:
    with new_session() as db:
        uid = db.scalar(select(User.id).where(User.username == name))
        assert uid is not None
        return uid


def fill_empty_tables(owner: uuid.UUID) -> list[str]:
    """One record of ``owner`` in every exported table that has none: the required columns, from the model itself
    (a reference points at a record that is there, a listed value is the first of its CHECK list). So a table added
    later is checked from the start too. The tables it filled."""
    filled = []
    with new_session() as db:
        chosen = export_data.Chosen(owner, frozenset(export_data.ALL_PARTS), None, True)
        where = export_data.conditions(chosen)
        for table in (t for t in Base.metadata.sorted_tables if t.name in export_data.PARTS):
            if db.scalar(select(func.count()).select_from(table).where(where[table.name])):
                continue
            checks = " ".join(str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint))
            values: dict[str, Any] = {}
            for c in table.c:
                if c.name == "user_id":
                    values[c.name] = owner
                elif c.primary_key and not c.foreign_keys and c.type.python_type is uuid.UUID:
                    values[c.name] = uuid.uuid4()
                elif c.nullable or c.default is not None or c.server_default is not None:
                    continue
                elif c.foreign_keys:
                    parent = next(iter(c.foreign_keys)).column.table
                    values[c.name] = db.scalar(select(parent.c.id).where(where[parent.name]).limit(1))
                elif listed := re.search(rf"\b{c.name} IN \('([^']+)'", checks):
                    values[c.name] = listed.group(1)
                elif isinstance(c.type, JSONB):
                    values[c.name] = [] if f"jsonb_typeof({c.name}) = 'array'" in checks else {}
                else:
                    samples = {str: "x", datetime: clock.now(), date: clock.now().date()}
                    values[c.name] = samples.get(c.type.python_type, 1)
            db.execute(table.insert().values(**values))
            filled.append(table.name)
        db.commit()
    return filled


# ---------------------------------------------------------------- nothing forgotten, nothing that must stay


def test_every_table_is_in_the_export_or_left_out_for_a_reason() -> None:
    tables = set(Base.metadata.tables)
    named = set(export_data.PARTS) | set(export_data.LEFT_OUT)
    assert tables - named == set(), "a new table: put it in PARTS or in LEFT_OUT (services/export_data.py)"
    assert named - tables == set()
    assert set(export_data.PARTS) & set(export_data.LEFT_OUT) == set()
    assert all(len(why) > 10 for why in export_data.LEFT_OUT.values())
    assert set(export_data.PARTS.values()) == {export_data.ALWAYS, *export_data.ALL_PARTS}
    for table, columns in export_data.HIDDEN.items():
        assert table in export_data.PARTS
        assert set(columns) <= set(Base.metadata.tables[table].c.keys()), table


def test_no_column_that_looks_like_a_secret_goes_out_unseen() -> None:
    open_ones = {
        (table, column.name)
        for table in export_data.PARTS
        for column in Base.metadata.tables[table].c
        if any(word in column.name.lower() for word in LOOKS_SECRET)
        and column.name not in export_data.HIDDEN.get(table, {})
        and column.type.python_type in (str, bytes)
    }
    assert open_ones - set(FINE) == set(), "hide it (HIDDEN) or say in FINE why it may go out"


def test_every_record_of_the_learner_is_there_and_nobody_elses(
    two: Any,  # noqa: F811
    tmp_path: Any,
    frozen: FrozenClock,
) -> None:
    a, a_conn, b, _ = two
    w = _world(a, a_conn, tmp_path, frozen)
    alice = user_id("alice")
    fill_empty_tables(alice)
    current, zf, names = made(a, deleted=True)

    chosen = export_data.Chosen(alice, frozenset(export_data.ALL_PARTS), None, True)
    missing: dict[str, tuple[str, int, int]] = {}
    empty = set()
    with new_session() as db:
        where = export_data.conditions(chosen)
        assert set(where) == set(export_data.PARTS)  # each table can be reached from the account
        for table, part in export_data.PARTS.items():
            t = Base.metadata.tables[table]
            owner = t.c.id if table == "users" else t.c.get("user_id")
            mine = where[table] if owner is None else owner == alice
            expected = db.scalar(select(func.count()).select_from(t).where(mine)) or 0
            got = len(rows(zf, names, table))
            if not expected:
                empty.add(table)
            if got != expected:
                missing[table] = (part, expected, got)
    assert missing == {}
    assert sorted(empty) == []
    manifest = json.loads(zf.read(names["data/manifest.json"]))
    assert manifest["records"]["courses"] == 1 and manifest["left_out"]["tables"] == export_data.LEFT_OUT
    assert manifest["missing_files"] == [] and manifest["recently_deleted"] is True
    ids = {r["id"] for r in rows(zf, names, "attempts")}
    assert w["attempt_id"] in ids

    everything = b"".join(zf.read(n) for n in zf.namelist())
    with new_session() as db:
        user = db.get(User, alice)
        token = db.scalar(select(ConnectorToken).where(ConnectorToken.user_id == alice))
        assert user is not None and token is not None
        for secret in (user.password_hash, token.token_hash):
            assert secret.encode() not in everything
    assert b"synthetic-applicant" not in everything  # the server's own records
    assert str(user_id("bob")).encode() not in everything

    _, theirs, _ = made(b, deleted=True)
    assert SECRET.encode() not in b"".join(theirs.read(n) for n in theirs.namelist())


# ---------------------------------------------------------------- confirming, telling, who may


def test_making_and_downloading_need_the_password_again(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    refused = owner_api.post("/exports", {})
    assert refused.status_code == 403 and refused.json()["code"] == "confirm_required"
    current, _, _ = made(owner_api)
    frozen.advance(minutes=6)
    again = owner_api.client.get(f"/api/v1/exports/{current['id']}/download")
    assert again.status_code == 403 and again.json()["code"] == "confirm_required"
    assert conn.client.post("/api/v1/exports", json={}, headers=conn.auth).status_code in (401, 403)
    assert conn.client.get(f"/api/v1/exports/{current['id']}/download", headers=conn.auth).status_code == 401


def test_the_learner_is_told_by_email_but_not_endlessly(owner_api: Api, box: Any) -> None:  # noqa: F811
    owner_api.confirm()
    _set_address(owner_api, box, "owner@example.org")

    def told() -> int:
        with new_session() as db:
            return (
                db.scalar(select(func.count()).select_from(MailMessage).where(MailMessage.kind == "export_made")) or 0
            )

    made(owner_api)
    assert told() == 1
    for _ in range(4):
        made(owner_api)
    assert told() == 3


# ---------------------------------------------------------------- the pages


def test_chats_focus_history_and_the_account(owner_api: Api) -> None:
    ids = owner_api.course_with_question()
    owner_api.post("/focus-sessions", block(5, ended=clock.now(), course_id=ids["course_id"])).raise_for_status()
    uid = user_id()
    with new_session() as db:
        top = AiChatFolder(user_id=uid, name="Exams")
        db.add(top)
        db.flush()
        inner = AiChatFolder(user_id=uid, name="June", parent_id=top.id)
        db.add(inner)
        db.flush()
        chat = AiConversation(user_id=uid, provider="chatgpt", title="Why ATP?", folder_id=inner.id)
        db.add(chat)
        db.flush()
        for position, (role, text) in enumerate((("user", "Why ATP?"), ("assistant", "It stores **energy**."))):
            db.add(
                AiMessage(
                    user_id=uid,
                    conversation_id=chat.id,
                    position=position,
                    role=role,
                    text=text,
                    model="gpt-test" if role == "assistant" else None,
                )
            )
        db.commit()
    current, zf, names = made(owner_api)
    assert current["counts"]["chats"] == 1
    page = next(n for n in names if n.startswith("chats/"))
    assert page.startswith("chats/Exams/June/") and page.endswith(" Why ATP-.md")
    text = zf.read(names[page]).decode()
    assert text.startswith("# Why ATP?\n") and "## ChatGPT (gpt-test), " in text and "It stores **energy**." in text

    focus = sheet(zf, names["focus.csv"])
    assert len(focus) == 1 and focus[0]["course"] == "Biology 101"
    history = sheet(zf, names["history.csv"])
    assert any("Export started" in h["what"] for h in history) and [h["at"] for h in history] == sorted(
        h["at"] for h in history
    )
    assert {r["type"] for r in rows(zf, names, "history")} >= {"auth.login", "export.created"}
    account = zf.read(names["account/account.md"]).decode()
    assert "# The account owner" in account and "Monday 60" in account and "Biology 101" not in account
    assert sheet(zf, names["Biology 101/concepts.csv"])[0]["concept"] == "Glycolysis"


def test_notes_come_with_their_earlier_versions(owner_api: Api) -> None:
    course = owner_api.post("/courses", {"title": "Physics"}).json()["id"]
    note = owner_api.post(
        "/notes", {"course_id": course, "client_note_id": str(uuid.uuid4()), "title": "Forces", "body": "new"}
    ).json()
    note_id = uuid.UUID(note.get("id") or note["note"]["id"])
    with new_session() as db:
        first = db.scalar(select(NoteRevision).where(NoteRevision.note_id == note_id))
        assert first is not None
        db.add(
            NoteRevision(
                user_id=first.user_id,
                note_id=note_id,
                kind="autosave",
                revision=9,
                title="Forces",
                body="old words",
                saved_at=first.saved_at,
            )
        )
        db.commit()
    _, zf, names = made(owner_api)
    earlier = [n for n in names if "/earlier versions/" in n]
    assert len(earlier) == 1 and zf.read(names[earlier[0]]) == b"old words"
    assert len(rows(zf, names, "note_revisions")) == 2


def test_an_open_simulation_never_shows_its_answer_key(owner_api: Api, conn: ConnectorApi) -> None:
    ids = owner_api.course_with_question()
    owner_api.answer(ids["question_id"])
    quiz = conn.post(
        "/quizzes",
        {
            "course_id": ids["course_id"],
            "title": "Trial",
            "mode": "diagnostic",
            "items": [mcq(ids["concept_id"]), mcq(ids["concept_id"])],
        },
    )
    quiz_id = _id(_ok(quiz), "quiz_id")
    current, zf, names = made(owner_api)
    assert current["counts"]["simulations"] == 1
    page = zf.read(names[next(n for n in names if "/simulations/" in n)]).decode()
    assert "Not submitted yet" in page and "Correct:" not in page
    asked = {i["question_id"] for i in rows(zf, names, "quiz_items")}
    unanswered = [q for q in rows(zf, names, "questions") if q["id"] in asked]
    assert len(unanswered) == 2
    assert all(q["rubric"] is None and "answer key is not in the export" in q["answer_key"] for q in unanswered)
    assert not any(b"correct_option" in zf.read(n) for n in zf.namelist())

    form = owner_api.get(f"/quizzes/{quiz_id}").json()
    answers = [{"question_id": i["question_id"], "option": "A"} for i in form["items"]]
    _ok(owner_api.post(f"/quizzes/{quiz_id}/submit", {"client_request_id": str(uuid.uuid4()), "answers": answers}))
    run_pending()
    _, zf, names = made(owner_api)
    page = zf.read(names[next(n for n in names if "/simulations/" in n)]).decode()
    assert "Submitted" in page and "Correct: " in page and "Your answer:" in page
    keyed = [q for q in rows(zf, names, "questions") if q["id"] in asked and q["rubric"]]
    assert len(keyed) == 2 and all("answer_key" not in q for q in keyed)
    given = sheet(zf, names["Biology 101/answers.csv"])
    assert [a["simulation"] for a in given] == ["", "Trial", "Trial"]


# ---------------------------------------------------------------- Recently deleted, chosen courses, missing files


def test_recently_deleted_only_when_asked_for(owner_api: Api) -> None:
    ids = owner_api.course_with_question()
    owner_api.answer(ids["question_id"])
    gone = owner_api.post("/courses", {"title": "Old course"}).json()["id"]
    owner_api.paste(gone, "# Old\n\nOld material.", title="Old file")
    removed = owner_api.paste(ids["course_id"], "# X\n\nRemoved file.", title="Removed").json()["id"]
    run_pending()
    _ok(owner_api.post("/sources/delete", {"source_ids": [removed]}))
    r = owner_api.client.request(
        "DELETE", f"/api/v1/courses/{gone}", json={"confirm_title": "Old course"}, headers=owner_api.headers()
    )
    assert r.status_code == 200, r.text
    view = owner_api.get("/exports").json()["recently_deleted"]
    assert view["items"] == 2 and view["bytes"] > 0

    _, zf, names = made(owner_api)
    assert not any("Old" in n or "Removed" in n or n.startswith("Recently deleted") for n in names)
    assert [c["title"] for c in rows(zf, names, "courses")] == ["Biology 101"]
    assert len(rows(zf, names, "sources")) == 1
    assert "waits in Recently deleted. Restore it first" in zf.read(names["README.txt"]).decode()

    current, zf, names = made(owner_api, deleted=True)
    waiting = [n for n in names if n.startswith("Recently deleted/")]
    assert any("Old course/material/" in n for n in waiting) and any(
        "Biology 101/material/Removed" in n for n in waiting
    )
    assert any(n.startswith("Biology 101/material/") for n in names)
    assert not any(n.startswith("Recently deleted/Biology 101/answers") for n in names)  # the answers are not deleted
    assert {c["title"] for c in rows(zf, names, "courses")} == {"Biology 101", "Old course"}
    assert current["counts"]["files"] == 3 and current["counts"]["answers"] == 1


def test_some_courses_leave_out_the_rest_of_the_account(owner_api: Api) -> None:
    a = owner_api.post("/courses", {"title": "Physics"}).json()["id"]
    b = owner_api.post("/courses", {"title": "Chemistry"}).json()["id"]
    uid = user_id()
    with new_session() as db:
        db.add(AiConversation(user_id=uid, provider="chatgpt", title="About physics", course_id=uuid.UUID(a)))
        db.add(AiConversation(user_id=uid, provider="chatgpt", title="About chemistry", course_id=uuid.UUID(b)))
        db.add(AiConversation(user_id=uid, provider="chatgpt", title="About nothing"))
        db.commit()
    _, zf, names = made(owner_api, course_ids=[a])
    assert [n.rsplit(" ", 2)[-2:] for n in names if n.startswith("chats/")] == [["About", "physics.md"]]
    assert "history.csv" not in names and "account/account.md" not in names and "data/users.json" not in names
    assert [c["title"] for c in rows(zf, names, "ai_conversations")] == ["About physics"]
    assert "you chose only some courses" in zf.read(names["README.txt"]).decode()


def test_a_file_the_server_lost_is_named(owner_api: Api) -> None:
    course = owner_api.post("/courses", {"title": "Physics"}).json()["id"]
    owner_api.paste(course, "# A\n\nText.", title="Lost file")
    run_pending()
    with new_session() as db:
        key = db.scalar(select(Source.storage_key))
        assert key is not None
        blob_path(key).unlink()
    current, zf, names = made(owner_api)
    assert current["counts"]["files"] == 0 and current["counts"]["missing_files"] == 1
    assert "NOT in this export" in zf.read(names["README.txt"]).decode()
    assert len(json.loads(zf.read(names["data/manifest.json"]))["missing_files"]) == 1


def test_an_export_asked_for_before_this_version_is_still_made(owner_api: Api) -> None:
    course = owner_api.post("/courses", {"title": "Physics"}).json()["id"]
    owner_api.confirm()
    _ok(owner_api.post("/exports", {}))
    with new_session() as db:
        row = db.scalar(select(Export))
        assert row is not None
        row.options = {"course_ids": [course], "material": True, "notes": True, "answers": True}
        db.commit()
    run_pending()
    assert owner_api.get("/exports").json()["current"]["state"] == "ready"
    with new_session() as db:
        row = db.scalar(select(Export))
        assert row is not None and exports.zip_path(row).exists()
