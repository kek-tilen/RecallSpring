"""Importing an Anki deck (F1, 2026-12-05): preview with counts and examples, facts into a course, long answers as a
source, reversed cards and history only on request, per sub-deck, update by note id, discard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.models import AuditEvent, Fact, FactAnswer, Source

from .anki_decks import apkg
from .conftest import Api


def course(api: Api, title: str, kind: str | None = None) -> str:
    r = api.post("/courses", {"title": title, **({"kind": kind} if kind else {})})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def stage(api: Api, path: Path) -> Any:
    return api.client.post(
        "/api/v1/imports/anki",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
        headers=api.headers(),
    )


def facts_of(course_id: str) -> list[Fact]:
    with new_session() as db:
        return list(db.scalars(select(Fact).where(Fact.course_id == course_id).order_by(Fact.created_at)))


def test_preview_then_import_into_one_course(owner_api: Api, tmp_path: Path) -> None:
    spanish = course(owner_api, "Spanish A2", "interest")
    r = stage(owner_api, apkg(tmp_path))
    assert r.status_code == 201, r.text
    view = r.json()
    assert view["deck"] == "Spanish A2" and view["has_history"] and view["previous"] is None
    assert view["counts"] == {"short": 2, "cloze_notes": 1, "cloze": 2, "long": 1, "skipped": 2, "reversed": 1}
    assert view["facts"] == 4 and view["suggested_course_id"] == spanish
    assert [s["name"] for s in view["subdecks"]] == ["Spanish A2::Food", "Spanish A2::Verbs"]
    assert view["examples"]["cloze"][0] == {"prompt": "Yo […] café por la mañana.", "answer": "tomo"}
    assert {"reason": "Image Occlusion", "notes": 1} in view["skipped_reasons"]
    # nothing is added before the learner imports; the deck itself is not kept
    assert facts_of(spanish) == []

    missing = owner_api.post(f"/imports/anki/{view['id']}/import", {})
    assert missing.status_code == 422 and missing.json()["code"] == "course_required"
    done = owner_api.post(f"/imports/anki/{view['id']}/import", {"course_id": spanish})
    assert done.status_code == 200, done.text
    out = done.json()
    assert out["created"] == 4 and out["with_history"] == 0 and len(out["sources"]) == 1
    facts = facts_of(spanish)
    assert [f.prompt for f in facts] == [
        "la cuchara",
        "el vaso",
        "Yo […] café por la mañana.",
        "Yo tomo café por la [time of day].",
    ]
    spoon = next(f for f in facts if f.prompt == "la cuchara")
    assert spoon.state == "new" and spoon.anki_key == "g-spoon:0" and spoon.group_name == "food"
    assert spoon.provenance["origin"] == "anki"
    assert not any(f.prompt == "the glass" for f in facts)  # reversed only on request
    with new_session() as db:
        source = db.get(Source, out["sources"][0]["id"])
        assert source is not None and source.origin == "import" and source.filename.endswith("(Anki).md")
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "anki.imported")) is not None
    listed = owner_api.get(f"/courses/{spanish}/facts").json()
    assert any(f["created_by"] == "anki" for f in listed["items"])
    # the plan is gone after the import
    assert owner_api.get(f"/imports/anki/{view['id']}").status_code == 404


def test_history_and_reversed_on_request(owner_api: Api, tmp_path: Path) -> None:
    spanish = course(owner_api, "Spanish A2", "interest")
    view = stage(owner_api, apkg(tmp_path, modern=False)).json()
    out = owner_api.post(f"/imports/anki/{view['id']}/import", {"course_id": spanish, "reverse": True, "history": True})
    assert out.status_code == 200, out.text
    assert out.json()["with_history"] == 1
    facts = {f.prompt: f for f in facts_of(spanish)}
    glass, back = facts["el vaso"], facts["the glass"]
    assert glass.pair_id == back.id and back.pair_id == glass.id
    spoon = facts["la cuchara"]
    with new_session() as db:
        answers = list(
            db.scalars(select(FactAnswer).where(FactAnswer.fact_id == spoon.id).order_by(FactAnswer.local_date))
        )
    # one counted answer a day: the miss of the first day (the Good right after it does not count), then two passes
    assert [(a.mode, a.passed, a.counted) for a in answers] == [
        ("anki", False, True),
        ("anki", True, True),
        ("anki", True, True),
    ]
    assert spoon.state == "recalled" and spoon.reviews == 3 and spoon.lapses == 1 and spoon.due_on is not None


def test_each_sub_deck_into_its_own_course(owner_api: Api, tmp_path: Path) -> None:
    food = course(owner_api, "Food")
    verbs = course(owner_api, "Verbs")
    view = stage(owner_api, apkg(tmp_path)).json()
    assert {s["name"]: s["suggested_course_id"] for s in view["subdecks"]} == {
        "Spanish A2::Food": food,
        "Spanish A2::Verbs": verbs,
    }
    half = owner_api.post(f"/imports/anki/{view['id']}/import", {"decks": {"Spanish A2::Food": food}})
    assert half.status_code == 422 and half.json()["code"] == "deck_without_course"
    out = owner_api.post(
        f"/imports/anki/{view['id']}/import", {"decks": {"Spanish A2::Food": food, "Spanish A2::Verbs": verbs}}
    ).json()
    assert {f.prompt for f in facts_of(food)} >= {"la cuchara", "el vaso"}
    assert {f.prompt for f in facts_of(verbs)} == {"Yo […] café por la mañana.", "Yo tomo café por la [time of day]."}
    assert [s["course_id"] for s in out["sources"]] == [verbs]  # the long answer was in Verbs


def test_the_same_deck_again_updates(owner_api: Api, tmp_path: Path) -> None:
    spanish = course(owner_api, "Spanish A2", "interest")
    first = stage(owner_api, apkg(tmp_path)).json()
    owner_api.post(f"/imports/anki/{first['id']}/import", {"course_id": spanish})
    spoon = next(f for f in facts_of(spanish) if f.anki_key == "g-spoon:0")
    owner_api.post(
        f"/facts/{spoon.id}/answers",
        {"client_request_id": "00000000-0000-4000-8000-000000000001", "mode": "typed", "text": "the spoon"},
    )

    # the learner changed the answer in Anki and exported again
    from . import anki_decks

    original = anki_decks.NOTES[0]
    anki_decks.NOTES[0] = (*original[:5], ["la cuchara", "a spoon"])
    try:
        again = stage(owner_api, apkg(tmp_path, name="deck2.apkg")).json()
    finally:
        anki_decks.NOTES[0] = original
    prev = again["previous"]
    assert prev["course_id"] == spanish and prev["changed"] == 1 and prev["new"] == 0 and prev["removed"] == 0
    out = owner_api.post(f"/imports/anki/{again['id']}/import", {"update": True}).json()
    assert out["updated"] == 1 and out["created"] == 0 and out["sources"] == []
    with new_session() as db:
        after = db.get(Fact, spoon.id)
        assert after is not None and after.answer == "a spoon" and after.reviews == 1  # the schedule stayed
    assert len(facts_of(spanish)) == 4


def test_not_a_deck_and_discard(owner_api: Api, tmp_path: Path) -> None:
    bad = tmp_path / "notes.apkg"
    bad.write_bytes(b"plain text")
    r = stage(owner_api, bad)
    assert r.status_code == 422 and r.json()["code"] == "not_an_anki_deck"
    pdf = tmp_path / "slides.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert stage(owner_api, pdf).status_code == 415
    view = stage(owner_api, apkg(tmp_path)).json()
    gone = owner_api.client.delete(f"/api/v1/imports/anki/{view['id']}", headers=owner_api.headers())
    assert gone.status_code == 200
    assert owner_api.get(f"/imports/anki/{view['id']}").status_code == 404
