"""An Anki deck through the chat (2026-12-06): the assistant only stages it, nothing is added; the learner's choice
on the form imports it exactly like Move in › Anki; Not now discards it; never another learner's deck."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from recallspring_api.main import create_app

from .anki_decks import apkg
from .conftest import Api, ConnectorApi, make_user
from .test_anki_import import course, facts_of


def stage(conn: ConnectorApi, path: Path) -> Any:
    return conn.client.post(
        "/api/v1/connector/imports/anki",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
        headers={**conn.auth, "Idempotency-Key": str(uuid.uuid4())},
    )


def test_a_staged_deck_adds_nothing_until_the_learner_imports_it(
    owner_api: Api, conn: ConnectorApi, tmp_path: Path
) -> None:
    spanish = course(owner_api, "Spanish A2", "interest")
    r = stage(conn, apkg(tmp_path))
    assert r.status_code == 201, r.text
    view = r.json()
    assert view["facts"] == 4 and view["suggested_course_id"] == spanish
    assert {"id": spanish, "title": "Spanish A2"} in view["courses"]  # the form's course choice
    assert facts_of(spanish) == []
    assert conn.get(f"/imports/anki/{view['id']}").json()["id"] == view["id"]
    # the web's Move in › Anki opens the same staged deck (apps without forms link there)
    assert owner_api.get(f"/imports/anki/{view['id']}").status_code == 200

    done = conn.post(f"/imports/anki/{view['id']}/import", {"course_id": spanish, "reverse": True})
    assert done.status_code == 200, done.text
    assert done.json()["created"] == 5 and len(facts_of(spanish)) == 5
    assert conn.get(f"/imports/anki/{view['id']}").status_code == 404  # finished


def test_not_now_discards_and_other_learners_cannot_reach_it(
    owner_api: Api, conn: ConnectorApi, tmp_path: Path
) -> None:
    view = stage(conn, apkg(tmp_path)).json()
    make_user("other")
    other = Api(TestClient(create_app()))
    assert other.login("other").status_code == 200
    assert other.get(f"/imports/anki/{view['id']}").status_code == 404
    assert conn.post(f"/imports/anki/{view['id']}/discard").json() == {"discarded": True}
    assert conn.get(f"/imports/anki/{view['id']}").status_code == 404
    bad = stage(conn, _text(tmp_path))
    assert bad.status_code == 415 and bad.json()["code"] == "not_an_anki_deck"


def _text(tmp: Path) -> Path:
    p = tmp / "notes.md"
    p.write_text("# not a deck\n", encoding="utf-8")
    return p


def test_a_sub_deck_can_be_left_out(owner_api: Api, conn: ConnectorApi, tmp_path: Path) -> None:
    food = course(owner_api, "Food")
    view = stage(conn, apkg(tmp_path)).json()
    out = conn.post(
        f"/imports/anki/{view['id']}/import",
        {"decks": {"Spanish A2::Food": food}, "leave_out": ["Spanish A2::Verbs"]},
    ).json()
    assert out["left_out"] == ["Spanish A2::Verbs"] and out["sources"] == []  # the long answer was in Verbs
    assert {f.prompt for f in facts_of(food)} == {"la cuchara", "el vaso"}
