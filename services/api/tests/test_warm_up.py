"""Exam-day warm-up (migration 0056, 2026-12-02): on the day of an exam, five short questions on what weighs most on
the exam's past papers and what the learner almost has. Answers are ordinary attempts; after each answer the
question's key points from the material; the learner's own self-check is kept apart from any grade."""

from __future__ import annotations

import uuid
from typing import Any

from recallspring_api.ingest.jobs import run_pending

from .conftest import BIOLOGY_MD, Api, ConnectorApi, FrozenClock


def _setup(api: Api, conn: ConnectorApi, grades: dict[str, int | None]) -> dict[str, Any]:
    """A course whose concepts each have one Bloom 2 open question, answered yesterday and graded as given
    (None: never answered); an exam tomorrow over the whole course."""
    course = api.post("/courses", {"title": "Biology 101"}).json()["id"]
    source = api.paste(course, BIOLOGY_MD).json()
    run_pending()
    sections = [s["id"] for s in api.sections(source["id"])]
    concepts: dict[str, str] = {}
    questions: dict[str, str] = {}
    for term, grade in grades.items():
        concept = api.post(
            f"/courses/{course}/concepts", {"term": term, "definition_draft": term, "source_section_ids": sections[:1]}
        ).json()
        question = api.post(
            "/questions",
            {
                "course_id": course,
                "concept_ids": [concept["id"]],
                "bloom_level": 2,
                "prompt": f"What is {term}?",
                "expected_points": [f"{term} point one", f"{term} point two"],
                "source_refs": sections[:1],
            },
        ).json()
        concepts[term], questions[term] = concept["id"], question["id"]
        if grade is None:
            continue
        attempt = api.answer(question["id"], text=f"About {term}.").json()
        body = {"status": "final", "grade": grade, "confidence": "high", "feedback": "Ok.", "evidence_refs": []}
        assert conn.post(f"/attempts/{attempt['attempt_id']}/assessments", body).status_code == 200
    target = conn.post(
        "/targets",
        {
            "course_id": course,
            "kind": "kolokvij",
            "name": "1. kolokvij",
            "due_date": "2026-11-21",
            "scope_description": "Everything",
            "scope": [],
        },
    ).json()
    return {"course": course, "concepts": concepts, "questions": questions, "target": target["id"]}


def _answer(api: Api, run_id: str, position: int, **fields: Any) -> Any:
    body = {"client_request_id": str(uuid.uuid4()), "kind": "answer", "answer_text": "My answer.", **fields}
    return api.post(f"/reviews/runs/{run_id}/items/{position}/answer", body)


def _exam_today(conn: ConnectorApi) -> dict[str, Any]:
    (today,) = conn.get("/plan").json()["exam_today"]
    return today["warm_up"]


def test_the_warm_up_asks_what_weighs_most_and_what_is_almost_solid(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    ids = _setup(
        owner_api,
        conn,
        {
            "Partial": 2,
            "Solid": 3,
            "Fragile": 1,
            "Heavy fragile": 1,
            "Heavier fragile": 1,
            "Transfer": 4,
            "Nothing": 0,
            "Never": None,
            "Weighty solid": 3,
        },
    )
    profile = conn.post(
        f"/targets/{ids['target']}/profile",
        {
            "item_types": [{"type": "open", "share": 1.0}],
            "bloom_mix": {"2": 1.0},
            "papers": [{"label": "2025", "total_points": 40}, {"label": "2024", "total_points": 40}],
            "topics": [
                {
                    "label": "A",
                    "concept_ids": [ids["concepts"]["Weighty solid"]],
                    "points": 30,
                    "where": "Q1",
                    "papers": ["2025", "2024"],
                },
                {
                    "label": "B",
                    "concept_ids": [ids["concepts"]["Heavier fragile"], ids["concepts"]["Heavy fragile"]],
                    "points": 25,
                    "where": "Q2",
                    "papers": ["2025", "2024"],
                },
                {"label": "C", "concept_ids": [ids["concepts"]["Partial"]], "points": 2, "where": "Q3"},
            ],
            "model_name": "Claude Sonnet 5.5",
        },
    )
    assert profile.status_code == 201, profile.text
    refused = owner_api.post("/reviews/warm-up", {"target_id": ids["target"]})
    assert refused.status_code == 409 and refused.json()["code"] == "not_exam_day"

    frozen.advance(days=2)  # the exam is today
    warm = _exam_today(conn)
    terms = [i["term"] for i in warm["items"]]
    # weight first; then almost solid; one Fragile at most and only when it weighs more; never Transfer, No evidence
    # or never studied
    assert terms[0] == "Weighty solid" and len(terms) == 4
    assert sum(t in ("Heavy fragile", "Heavier fragile") for t in terms) == 1
    assert set(terms) >= {"Partial", "Solid"} and not set(terms) & {"Fragile", "Transfer", "Nothing", "Never"}
    assert (warm["minutes"], warm["run_id"], warm["done"]) == (8, None, None)
    run = owner_api.post("/reviews/warm-up", {"target_id": ids["target"]}).json()["run"]
    assert [i["term"] for i in run["items"]] == terms
    by_term = {i["term"]: i["papers"] for i in run["items"]}
    assert by_term["Weighty solid"] == {"on": 2, "of": 2} and by_term["Solid"] is None


def test_a_warm_up_is_answered_shows_key_points_and_keeps_the_self_check_apart(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    ids = _setup(owner_api, conn, {"Partial": 2, "Solid": 3})
    frozen.advance(days=2)
    started = owner_api.post("/reviews/warm-up", {"target_id": ids["target"]})
    assert started.status_code == 200, started.text
    run = started.json()["run"]
    assert started.json()["started"] is True
    assert (run["kind"], run["target_id"], run["target_name"]) == ("warm_up", ids["target"], "1. kolokvij")
    assert [i["term"] for i in run["items"]] == ["Partial", "Solid"]
    assert (run["items"][0]["self_check"], run["items"][0]["key_points"]) == (None, [])  # shown once answered

    # a warm-up is not a review: Review now does not list it, and an ordinary review can be open next to it
    assert owner_api.get("/reviews/runs").json()["items"] == []
    early = owner_api.post(f"/reviews/runs/{run['id']}/items/0/self-check", {"self_check": "got_it"})
    assert early.status_code == 409 and early.json()["code"] == "not_answered"

    after = _answer(owner_api, run["id"], 0).json()
    item = after["items"][0]
    assert item["key_points"] == ["Partial point one", "Partial point two"]
    assert item["sources"] and item["sources"][0].startswith("Lecture notes, ")
    bad = owner_api.post(f"/reviews/runs/{run['id']}/items/0/self-check", {"self_check": "perfect"})
    assert bad.status_code == 422
    checked = owner_api.post(f"/reviews/runs/{run['id']}/items/0/self-check", {"self_check": "partly"})
    assert checked.status_code == 200, checked.text
    assert checked.json()["items"][0]["self_check"] == "partly"
    assert checked.json()["items"][0]["answer"]["grade"] is None  # the self-check is not a grade

    # leaving and coming back continues it; the plan shows it as under way
    again = owner_api.post("/reviews/warm-up", {"target_id": ids["target"]}).json()
    assert again["started"] is False and again["run"]["id"] == run["id"]
    assert _exam_today(conn)["run_id"] == run["id"]

    done = _answer(owner_api, run["id"], 1).json()
    assert done["open"] is False
    owner_api.post(f"/reviews/runs/{run['id']}/items/1/self-check", {"self_check": "got_it"})
    warm = _exam_today(conn)
    assert warm["done"] == {"answered": 2, "got_it": 1, "not_yet": ["Partial"], "total": 2}
    # the same day it is not started again
    assert owner_api.post("/reviews/warm-up", {"target_id": ids["target"]}).json()["run"]["id"] == run["id"]


def test_nothing_to_warm_up_and_other_learners(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    ids = _setup(owner_api, conn, {"Never": None, "Transfer": 4})
    frozen.advance(days=2)
    assert _exam_today(conn) == {"items": [], "minutes": 0, "run_id": None, "done": None}
    r = owner_api.post("/reviews/warm-up", {"target_id": ids["target"]})
    assert r.status_code == 200 and r.json() == {"run": None, "started": False}
    missing = owner_api.post("/reviews/warm-up", {"target_id": str(uuid.uuid4())})
    assert missing.status_code == 404


def test_self_check_is_only_for_a_warm_up(owner_api: Api, frozen: FrozenClock) -> None:
    ids = owner_api.course_with_question()
    owner_api.answer(ids["question_id"], kind="dont_know", text="")
    frozen.advance(days=1)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    _answer(owner_api, run["id"], 0)
    r = owner_api.post(f"/reviews/runs/{run['id']}/items/0/self-check", {"self_check": "got_it"})
    assert r.status_code == 409 and r.json()["code"] == "not_warm_up"
