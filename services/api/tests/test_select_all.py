"""Closed questions with several correct options (F2, 2026-12-05): three scoring rules as a course default, the
count display (hidden, via points, shown), grades that keep their rule, editing, and the assistant's suggestion."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from recallspring_api.db import new_session
from recallspring_api.learning import select_all
from recallspring_api.models import Question

from .conftest import Api, ConnectorApi, FrozenClock, in_days
from .test_planning_and_simulations import course_with_concepts, target
from .test_review_runs import _answer, _two_due

OPTIONS = [
    {"key": "A", "text": "-sV"},
    {"key": "B", "text": "-O"},
    {"key": "C", "text": "-p-"},
    {"key": "D", "text": "-A"},
    {"key": "E", "text": "-Pn"},
]


@pytest.mark.parametrize(
    ("rule", "ticked", "expected"),
    [
        ("no_penalty", ["B", "D"], 1.0),
        ("no_penalty", ["B"], 0.5),
        ("no_penalty", ["B", "C"], 0.5),  # no more ticks than correct options: no penalty
        ("no_penalty", ["A", "B", "C"], 0.0),  # one tick too many costs one
        ("no_penalty", ["A", "B", "C", "D", "E"], 0.0),  # ticking everything does not win
        ("penalty", ["B", "C"], 0.0),
        ("penalty", ["B", "D", "E"], 0.5),
        ("voids", ["B"], 0.5),  # no wrong tick: partial credit
        ("voids", ["B", "D", "E"], 0.0),
        ("penalty", [], 0.0),
        ("no_penalty", [], 0.0),
    ],
)
def test_the_three_rules(rule: str, ticked: list[str], expected: float) -> None:
    assert select_all.score(rule, ["B", "D"], ticked) == pytest.approx(expected)


def test_score_to_grade() -> None:
    assert [select_all.grade(v) for v in (1.0, 0.5, 0.25, 0.0)] == [3, 2, 1, 0]
    assert select_all.grade(1.0, review=True) == 2  # recognition: Partial in a review, like a single choice


def multi_item(concept: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "multi",
        "prompt": "Which options identify the operating system?",
        "concept_ids": [concept],
        "options": OPTIONS,
        "correct_options": ["B", "D"],
        "points": 2,
        **extra,
    }


def make(conn: ConnectorApi, course: str, *items: dict[str, Any]) -> Any:
    return conn.post("/quizzes", {"course_id": course, "title": "Midterm 2 practice", "items": list(items)})


def test_a_simulation_scores_by_the_course_rule_and_keeps_it(owner_api: Api, conn: ConnectorApi) -> None:
    course, ids = course_with_concepts(owner_api, conn, ["OS detection"], known=True)
    concept = ids["OS detection"]
    bad = make(conn, course, multi_item(concept, correct_options=["F"]))
    assert bad.status_code == 422 and bad.json()["code"] == "invalid_multi"
    every = make(conn, course, multi_item(concept, correct_options=["A", "B", "C", "D", "E"]))
    assert every.status_code == 422

    style = owner_api.put(f"/courses/{course}/exam-style", {"rule": "penalty", "count_display": "hidden"})
    assert style.status_code == 200 and style.json()["rule"] == "penalty"
    quiz = make(conn, course, multi_item(concept)).json()
    form = owner_api.post(f"/quizzes/{quiz['quiz_id']}/open").json()
    item = form["items"][0]
    # hidden: the points wait until the answer, so they do not give the number away; no key before submitting
    assert item["type"] == "multi" and item["points_hidden"] is True and item["select"] is None
    assert "correct_options" not in str(form)
    wrong = owner_api.post(
        f"/quizzes/{quiz['quiz_id']}/submit",
        {"client_request_id": str(uuid.uuid4()), "answers": [{"question_id": item["question_id"], "options": ["F"]}]},
    )
    assert wrong.status_code == 422 and wrong.json()["code"] == "invalid_option"
    done = owner_api.post(
        f"/quizzes/{quiz['quiz_id']}/submit",
        {
            "client_request_id": str(uuid.uuid4()),
            "answers": [{"question_id": item["question_id"], "options": ["B", "D", "E"]}],
        },
    ).json()
    result = done["items"][0]
    assert result["earned"] == 1.0 and result["grade"] == 2 and result["points"] == 2
    assert result["selected_options"] == ["B", "D", "E"] and result["correct_options"] == ["B", "D"]
    assert result["scoring"]["rule"] == "penalty" and result["scoring"]["count_display"] == "hidden"
    assert result["answer"] == "B) -O; D) -A; E) -Pn"
    assert "Wrong ticks subtract" in result["feedback"]

    # a later change of the rule never regrades
    owner_api.put(f"/courses/{course}/exam-style", {"rule": "voids", "count_display": "shown"})
    again = owner_api.get(f"/quizzes/{quiz['quiz_id']}").json()
    assert again["items"][0]["earned"] == 1.0


def test_via_points_needs_one_point_per_correct_option(owner_api: Api, conn: ConnectorApi) -> None:
    course, ids = course_with_concepts(owner_api, conn, ["OS detection"], known=True)
    owner_api.put(f"/courses/{course}/exam-style", {"rule": "no_penalty", "count_display": "points"})
    r = make(conn, course, multi_item(ids["OS detection"], points=3))
    assert r.status_code == 422 and r.json()["code"] == "points_reveal_count"
    shown = make(conn, course, multi_item(ids["OS detection"], points=3, count_display="shown")).json()
    item = owner_api.post(f"/quizzes/{shown['quiz_id']}/open").json()["items"][0]
    assert item["select"] == 2 and item["points"] == 3 and item["count_display"] == "shown"
    via = make(conn, course, multi_item(ids["OS detection"])).json()
    item = owner_api.post(f"/quizzes/{via['quiz_id']}/open").json()["items"][0]
    assert item["points"] == 2 and item["select"] is None and item["count_display"] == "points"
    assert item["points_hidden"] is False


def test_editing_a_closed_question_keeps_earlier_grades(owner_api: Api, conn: ConnectorApi) -> None:
    course, ids = course_with_concepts(owner_api, conn, ["OS detection"], known=True)
    quiz = make(conn, course, multi_item(ids["OS detection"])).json()["quiz_id"]
    qid = owner_api.post(f"/quizzes/{quiz}/open").json()["items"][0]["question_id"]
    owner_api.post(
        f"/quizzes/{quiz}/submit",
        {"client_request_id": str(uuid.uuid4()), "answers": [{"question_id": qid, "options": ["B"]}]},
    )
    edit = {
        "prompt": "Which option detects the OS?",
        "options": OPTIONS,
        "correct_options": ["B"],
        "count_display": None,
        "points": 1,
    }
    r = owner_api.put(f"/quizzes/{quiz}/questions/{qid}", edit)
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["type"] == "mcq"  # one correct option: a single choice now
    results = owner_api.get(f"/quizzes/{quiz}").json()["items"][0]
    assert results["grade"] == 2 and results["scoring"]["score"] == 0.5  # graded before the edit, as it was
    with new_session() as db:
        q = db.get(Question, uuid.UUID(qid))
        assert q is not None and q.rubric["correct_option"] == "B" and len(q.rubric["edited_at"]) == 1
    bad = owner_api.put(f"/quizzes/{quiz}/questions/{qid}", {**edit, "correct_options": ["A", "B", "C", "D", "E"]})
    assert bad.status_code == 422


def test_the_assistants_suggestion_applies_when_the_analysis_is_confirmed(owner_api: Api, conn: ConnectorApi) -> None:
    course, ids = course_with_concepts(owner_api, conn, ["OS detection"])
    t = target(conn, course, "Midterm 2", in_days(30), [{"kind": "concept", "concept_id": ids["OS detection"]}])
    style = {
        "rule": "penalty",
        "count_display": "points",
        "evidence": ["Page 1: wrong answers subtract points.", "Q3 has 2 points and 2 correct options."],
    }
    profile = conn.post(
        f"/targets/{t['id']}/profile",
        {"topics": [{"label": "OS detection", "concept_ids": [ids["OS detection"]], "points": 4}], "select_all": style},
    )
    assert profile.status_code == 201, profile.text
    assert "scoring rule and count display" in profile.json()["confirm"]
    waiting = owner_api.get(f"/courses/{course}/exam-style").json()
    assert waiting["rule"] == "no_penalty" and waiting["suggestion"]["rule"] == "penalty"
    assert waiting["suggestion"]["evidence"] == style["evidence"]
    profile_id = profile.json()["profile"]["id"]
    assert conn.post(f"/targets/{t['id']}/profile/confirm", {"profile_id": profile_id}).status_code == 200
    applied = owner_api.get(f"/courses/{course}/exam-style").json()
    assert (applied["rule"], applied["count_display"], applied["suggestion"]) == ("penalty", "points", None)


def test_a_suggestion_can_be_set_aside(owner_api: Api, conn: ConnectorApi) -> None:
    course, ids = course_with_concepts(owner_api, conn, ["OS detection"])
    t = target(conn, course, "Midterm 2", in_days(30), [{"kind": "concept", "concept_id": ids["OS detection"]}])
    style = {"rule": "voids", "count_display": "shown", "evidence": ["Page 1: a wrong answer voids the question."]}
    conn.post(
        f"/targets/{t['id']}/profile",
        {"topics": [{"label": "OS detection", "concept_ids": [ids["OS detection"]], "points": 4}], "select_all": style},
    )
    out = owner_api.post(f"/courses/{course}/exam-style/dismiss").json()
    assert out["suggestion"] is None and out["rule"] == "no_penalty"


def test_a_select_all_question_in_a_review(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    with new_session() as db:
        question = db.get(Question, uuid.UUID(ids["second_question_id"]))
        assert question is not None
        question.question_type = "multi"
        question.options = OPTIONS[:3]
        question.rubric = {**question.rubric, "correct_options": ["A", "B"], "count_display": "shown"}
        db.commit()
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    item = run["items"][1]
    assert item["question_type"] == "multi" and item["select"] == 2 and "correct_options" not in str(item["options"])
    empty = _answer(owner_api, run["id"], 1, options=[])
    assert empty.status_code == 422
    checked = _answer(owner_api, run["id"], 1, options=["A", "B"]).json()["items"][1]["answer"]
    # fully right is Partial in a review, like a single choice
    assert (checked["grade"], checked["evaluator_kind"]) == (2, "deterministic")
    assert checked["selected_options"] == ["A", "B"] and checked["correct_options"] == ["A", "B"]
    assert checked["scoring"]["rule"] == "no_penalty"
