"""Cheat sheets (2026-11-28, migration 0044): lines only with a source, the learner's changes kept, carried over."""

from __future__ import annotations

import uuid
import zipfile
from io import BytesIO
from typing import Any

from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.models import AuditEvent, CheatSheetItem

from .conftest import Api, ConnectorApi, FrozenClock, make_user, run_pending

LECTURE_1 = "# Energy\n\n## ATP\n\nATP stores energy in phosphate bonds.\n\n## NADH\n\nNADH carries electrons.\n"
LECTURE_2 = "# Respiration\n\n## Glycolysis\n\nGlucose is split in the cytoplasm.\n"


def _course(api: Api, title: str = "Biology 101") -> dict[str, Any]:
    course = api.post("/courses", {"title": title}).json()["id"]
    first = api.paste(course, LECTURE_1, title="Lecture 1").json()["id"]
    second = api.paste(course, LECTURE_2, title="Lecture 2").json()["id"]
    run_pending()
    s1, s2 = api.sections(first), api.sections(second)
    sections = {"ATP": s1[1]["id"], "NADH": s1[2]["id"], "Glycolysis": s2[1]["id"]}
    ids = {}
    for term, section in sections.items():
        r = api.post(f"/courses/{course}/concepts", {"term": term, "source_section_ids": [section]})
        assert r.status_code == 201, r.text
        ids[term] = r.json()["id"]
    return {"id": course, "concepts": ids, "sections": sections}


def _target(conn: ConnectorApi, course: str, name: str = "1. kolokvij", due: str = "2026-11-29") -> str:
    r = conn.post(
        "/targets", {"course_id": course, "kind": "kolokvij", "name": name, "due_date": due, "scope_description": "All"}
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _note(api: Api, course: str, body: str = "ATP: think of a charged battery.") -> str:
    r = api.post(
        "/notes", {"course_id": course, "client_note_id": str(uuid.uuid4()), "title": "Mnemonics", "body": body}
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _point(c: dict[str, Any], term: str, text: str) -> dict[str, Any]:
    return {"concept_id": c["concepts"][term], "kind": "point", "text": text, "evidence_refs": [c["sections"][term]]}


def _write(conn: ConnectorApi, target: str, items: list[dict[str, Any]], key: str | None = None) -> Any:
    return conn.post(f"/targets/{target}/cheat-sheet/items", {"items": items, "model_name": "test-model"}, key=key)


def _lines(api: Api, target: str) -> dict[str, list[dict[str, Any]]]:
    view = api.get(f"/targets/{target}/cheat-sheet").json()
    return {c["term"]: c["items"] for g in view["groups"] for c in g["concepts"]}


def _actions() -> list[str]:
    with new_session() as db:
        return list(db.scalars(select(AuditEvent.action).order_by(AuditEvent.occurred_at)))


def test_lines_need_a_source_of_this_course(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    c = _course(owner_api)
    other = _course(owner_api, "Chemistry")
    target = _target(conn, c["id"])
    note = _note(owner_api, c["id"])
    other_note = _note(owner_api, other["id"])
    atp = c["concepts"]["ATP"]

    r = _write(
        conn,
        target,
        [
            _point(c, "ATP", "Energy in phosphate bonds."),
            {
                "concept_id": atp,
                "kind": "formula",
                "text": "Hydrolysis",
                "formula": r"\mathrm{ATP} \to \mathrm{ADP}",
                "evidence_refs": [c["sections"]["ATP"]],
            },
            {"concept_id": atp, "kind": "note", "text": "A charged battery.", "note_id": note},
            {"concept_id": atp, "kind": "point", "text": "Made up.", "evidence_refs": []},
            {"concept_id": atp, "kind": "point", "text": "Wrong course.", "evidence_refs": [other["sections"]["ATP"]]},
            {"concept_id": atp, "kind": "formula", "text": "No formula", "evidence_refs": [c["sections"]["ATP"]]},
            {"concept_id": atp, "kind": "note", "text": "Other course note.", "note_id": other_note},
        ],
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["saved"] == 3 and body["replaced"] == 0
    assert [x["index"] for x in body["rejected"]] == [3, 4, 5, 6]
    assert body["web_path"] == f"/exams/{target}/cheat-sheet"

    view = owner_api.get(f"/targets/{target}/cheat-sheet").json()
    assert [g["title"] for g in view["groups"]] == ["Lecture 1.md", "Lecture 2.md"]
    items = _lines(owner_api, target)["ATP"]
    assert [i["kind"] for i in items] == ["point", "formula", "note"]
    assert items[0]["refs"][0]["section_id"] == c["sections"]["ATP"] and items[0]["provider"] == "claude_app"
    assert items[0]["model"] == "test-model"
    assert items[1]["formula"] == r"\mathrm{ATP} \to \mathrm{ADP}"
    assert items[2]["note"]["id"] == note and items[2]["refs"] == []
    assert view["counts"]["points"] == 2 and view["counts"]["notes"] == 1 and view["counts"]["without_lines"] == 2
    # the optional parts are off by default
    assert view["options"]["length"] == "none" and view["options"]["include"]["mistakes"] is False
    assert view["options"]["include"]["review_first"] is False
    assert "cheat_sheet.written" in _actions()

    # nothing with a source: refused as a whole; a concept outside the scope: refused before anything
    bad = _write(conn, target, [{"concept_id": atp, "kind": "point", "text": "x", "evidence_refs": ["nope"]}])
    assert bad.status_code == 422 and bad.json()["code"] == "nothing_saved"
    outside = _write(conn, target, [_point(other, "ATP", "Other course")])
    assert outside.status_code == 422 and outside.json()["code"] == "concept_not_in_scope"


def test_rewrite_keeps_pinned_and_edited_lines(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    c = _course(owner_api)
    target = _target(conn, c["id"])
    _write(conn, target, [_point(c, "ATP", "First."), _point(c, "ATP", "Second."), _point(c, "ATP", "Third.")])
    first, second, third = _lines(owner_api, target)["ATP"]

    assert owner_api.patch(f"/cheat-sheet-items/{first['id']}", {"pinned": True}).json()["pinned"] is True
    edited = owner_api.patch(f"/cheat-sheet-items/{second['id']}", {"edited_text": "Second, my words."}).json()
    assert edited["text"] == "Second, my words." and edited["original_text"] == "Second." and edited["edited"]
    assert owner_api.patch(f"/cheat-sheet-items/{third['id']}", {"hidden": True}).json()["hidden"] is True

    r = _write(conn, target, [_point(c, "ATP", "New.")])
    assert r.json()["replaced"] == 1  # only the hidden, unpinned, unedited line
    texts = [i["text"] for i in _lines(owner_api, target)["ATP"]]
    assert sorted(texts) == ["First.", "New.", "Second, my words."]

    back = owner_api.patch(f"/cheat-sheet-items/{second['id']}", {"revert_edit": True}).json()
    assert back["text"] == "Second." and back["edited"] is False
    empty = owner_api.patch(f"/cheat-sheet-items/{second['id']}", {"edited_text": "   "})
    assert empty.status_code == 422 and empty.json()["code"] == "empty_line"

    removed = owner_api.patch(f"/cheat-sheet-items/{first['id']}", {"removed": True}).json()
    assert removed["removed"] is True
    assert "First." not in [i["text"] for i in _lines(owner_api, target)["ATP"]]
    blocked = owner_api.patch(f"/cheat-sheet-items/{first['id']}", {"pinned": False})
    assert blocked.status_code == 409 and blocked.json()["code"] == "line_removed"
    assert owner_api.patch(f"/cheat-sheet-items/{first['id']}", {"removed": False}).json()["removed"] is False
    assert "First." in [i["text"] for i in _lines(owner_api, target)["ATP"]]
    with new_session() as db:  # soft delete only: every line the assistant replaced is still there
        assert db.query(CheatSheetItem).count() == 4
    assert _actions().count("cheat_sheet.line_changed") == 6  # the refused ones change nothing


def test_options_mistakes_and_markdown(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    c = _course(owner_api)
    target = _target(conn, c["id"])
    _write(conn, target, [_point(c, "ATP", "Energy in bonds."), _point(c, "NADH", "Carries electrons.")])
    nadh = _lines(owner_api, target)["NADH"][0]
    owner_api.patch(f"/cheat-sheet-items/{nadh['id']}", {"hidden": True})
    conn.post("/concepts/known", {"concept_ids": [c["concepts"]["ATP"]], "reason": "lectures"})
    question = owner_api.post(
        "/questions", {"course_id": c["id"], "concept_ids": [c["concepts"]["ATP"]], "bloom_level": 2, "prompt": "Why?"}
    ).json()["id"]
    attempt = conn.post(
        "/attempts",
        {
            "question_id": question,
            "client_request_id": str(uuid.uuid4()),
            "answer_text": "Because.",
            "captured_via": "answer_form",
        },
    ).json()["attempt_id"]
    graded = conn.post(
        f"/attempts/{attempt}/assessments",
        {"status": "final", "grade": 2, "confidence": "high", "feedback": "Partly.", "gaps": ["No phosphate bonds"]},
    )
    assert graded.status_code == 200, graded.text

    view = owner_api.get(f"/targets/{target}/cheat-sheet").json()
    assert view["mistakes"][0]["term"] == "ATP" and view["mistakes"][0]["gaps"] == ["No phosphate bonds"]
    assert view["mistakes"][0]["attempt_id"] == attempt

    md = owner_api.get(f"/targets/{target}/cheat-sheet.md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert "attachment" in md.headers["content-disposition"]
    assert "Energy in bonds." in md.text and "Lecture 1.md" in md.text
    assert "Carries electrons." not in md.text  # hidden
    assert "Your mistakes" not in md.text  # off by default

    options = {"length": "one", "both_sides": True, "columns": 3, "include": {"mistakes": True, "refs": False}}
    r = owner_api.put(f"/targets/{target}/cheat-sheet/options", options)
    assert r.status_code == 200, r.text
    assert r.json()["options"]["include"] == {
        "key_points": True,
        "notes": True,
        "mistakes": True,
        "review_first": False,
        "refs": False,
    }
    md = owner_api.get(f"/targets/{target}/cheat-sheet.md").text
    assert "## Your mistakes" in md and "No phosphate bonds" in md and "Lecture 1.md," not in md
    bad = owner_api.put(f"/targets/{target}/cheat-sheet/options", {"columns": 5})
    assert bad.status_code == 422
    assert "cheat_sheet.options_changed" in _actions()


def test_a_new_exam_starts_from_the_course_sheets(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    c = _course(owner_api)
    midterm = _target(conn, c["id"], "1. kolokvij", "2026-11-29")
    _write(conn, midterm, [_point(c, "ATP", "From the midterm.")])
    line = _lines(owner_api, midterm)["ATP"][0]
    owner_api.patch(f"/cheat-sheet-items/{line['id']}", {"edited_text": "My midterm words."})

    final = _target(conn, c["id"], "Izpit", "2027-01-20")
    carried = _lines(owner_api, final)["ATP"]
    assert [i["text"] for i in carried] == ["My midterm words."]
    assert carried[0]["carried_over"] is True and carried[0]["edited"] is True
    # read again: the same lines with the same IDs (made once, on the first read)
    assert _lines(owner_api, final)["ATP"][0]["id"] == carried[0]["id"]
    # the connector reads the same sheet
    compact = conn.get(f"/targets/{final}/cheat-sheet").json()
    atp = next(x for x in compact["concepts"] if x["term"] == "ATP")
    assert atp["lines"][0]["id"] == carried[0]["id"] and "NADH" in compact["without_lines"]


def test_only_the_owner_sees_or_changes_a_sheet(
    owner_api: Api, conn: ConnectorApi, client: Any, frozen: FrozenClock
) -> None:
    c = _course(owner_api)
    target = _target(conn, c["id"])
    _write(conn, target, [_point(c, "ATP", "Mine.")])
    item = _lines(owner_api, target)["ATP"][0]["id"]

    make_user("someone")
    other = Api(client)
    assert other.login("someone").status_code == 200
    assert other.get(f"/targets/{target}/cheat-sheet").status_code == 404
    assert other.get(f"/targets/{target}/cheat-sheet.md").status_code == 404
    assert other.patch(f"/cheat-sheet-items/{item}", {"hidden": True}).status_code == 404
    assert other.put(f"/targets/{target}/cheat-sheet/options", {"columns": 1}).status_code == 404


def test_a_retried_write_is_saved_once(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    c = _course(owner_api)
    target = _target(conn, c["id"])
    key = str(uuid.uuid4())
    first = _write(conn, target, [_point(c, "ATP", "Once.")], key=key)
    again = _write(conn, target, [_point(c, "ATP", "Once.")], key=key)
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert [i["text"] for i in _lines(owner_api, target)["ATP"]] == ["Once."]


def test_the_export_holds_cheat_sheets_with_notes(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    c = _course(owner_api)
    target = _target(conn, c["id"])
    _write(conn, target, [_point(c, "ATP", "Energy in bonds.")])
    owner_api.confirm()
    r = owner_api.post("/exports", {"notes": True, "material": False, "answers": False})
    assert r.status_code == 202, r.text
    run_pending()
    current = owner_api.get("/exports").json()["current"]
    assert current["state"] == "ready" and current["counts"]["cheat_sheets"] == 1
    zf = zipfile.ZipFile(BytesIO(owner_api.client.get(f"/api/v1/exports/{current['id']}/download").content))
    sheet = next(n for n in zf.namelist() if "/cheat sheets/" in n)
    assert sheet.endswith("Biology 101/cheat sheets/1. kolokvij.md")
    assert "Energy in bonds." in zf.read(sheet).decode()
