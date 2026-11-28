"""Review now runs (migration 0045, 2026-11-28): the review is kept, so the learner can leave and continue where
they stopped, look back at saved answers, change one while it waits for a grade, and leave a note for the
assistant. A concept with only a multiple-choice question is asked that way and checked at once, without a model."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient

from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import Attempt, Question

from .conftest import Api, ConnectorApi, FrozenClock, make_user


def _two_due(api: Api, frozen: FrozenClock) -> dict[str, str]:
    """Glycolysis and Krebs cycle, each with one open question, both due (answered "I don't know" yesterday)."""
    ids = api.course_with_question()
    krebs = api.post(
        f"/courses/{ids['course_id']}/concepts",
        {
            "term": "Krebs cycle",
            "definition_draft": "Oxidises acetyl-CoA",
            "source_section_ids": ids["section_ids"][:1],
        },
    ).json()
    second = api.post(
        "/questions",
        {
            "course_id": ids["course_id"],
            "concept_ids": [krebs["id"]],
            "bloom_level": 2,
            "prompt": "Where does the Krebs cycle run?",
            "expected_points": ["in the mitochondria"],
            "source_refs": ids["section_ids"][:1],
        },
    ).json()
    api.answer(ids["question_id"], kind="dont_know", text="")
    api.answer(second["id"], kind="dont_know", text="")
    frozen.advance(days=1)
    return {**ids, "krebs_id": krebs["id"], "second_question_id": second["id"]}


def _answer(api: Api, run_id: str, position: int, **fields: Any) -> Any:
    body = {"client_request_id": str(uuid.uuid4()), "kind": "answer", "answer_text": "My answer.", **fields}
    return api.post(f"/reviews/runs/{run_id}/items/{position}/answer", body)


def test_leaving_and_coming_back_continues_the_same_review(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    started = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]})
    assert started.status_code == 200, started.text
    run = started.json()["run"]
    assert started.json()["started"] is True
    assert [(i["term"], i["question_type"], i["answer"]) for i in run["items"]] == [
        ("Glycolysis", "open", None),
        ("Krebs cycle", "open", None),
    ]
    assert run["next_position"] == 0 and run["open"] is True and run["expires_at"]

    r = _answer(owner_api, run["id"], 0, answer_text="Cytoplasm, two pyruvate.", learner_note="  Lab, not slides. ")
    assert r.status_code == 200, r.text
    after = r.json()
    first = after["items"][0]["answer"]
    assert (after["answered"], after["next_position"]) == (1, 1)
    assert first["answer_text"] == "Cytoplasm, two pyruvate." and first["learner_note"] == "Lab, not slides."
    assert first["status"] == "saved_awaiting_evaluation" and first["can_change"] is True and first["grade"] is None

    # the learner leaves; the Review page offers Continue review, and starting again continues the same run
    listed = owner_api.get("/reviews/runs").json()["items"]
    assert [(r["id"], r["answered"], r["total"], r["next_position"], r["states"]) for r in listed] == [
        (run["id"], 1, 2, 1, ["answer", None])
    ]
    frozen.advance(hours=3)
    again = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()
    assert again["started"] is False and again["run"]["id"] == run["id"]
    assert again["run"]["next_position"] == 1 and again["run"]["items"][0]["answer"]["answer_text"] == (
        "Cytoplasm, two pyruvate."
    )

    # answering the last question finishes it; nothing is asked twice while the answers wait for a grade
    done = _answer(owner_api, run["id"], 1, kind="dont_know", answer_text="").json()
    assert (done["end_reason"], done["open"], done["next_position"]) == ("finished", False, None)
    assert owner_api.get("/reviews/runs").json()["items"] == []
    fresh = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()
    assert fresh["run"] is None and [w["term"] for w in fresh["waiting"]] == ["Glycolysis"]
    assert owner_api.get(f"/reviews/runs/{run['id']}").json()["answered"] == 2


def test_one_answer_per_question_unless_it_is_changed(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    request_id = str(uuid.uuid4())
    first = _answer(owner_api, run["id"], 0, client_request_id=request_id)
    # the same request again (a lost response) is the same answer, not a second one
    assert _answer(owner_api, run["id"], 0, client_request_id=request_id).status_code == 200
    second = _answer(owner_api, run["id"], 0)
    assert second.status_code == 409 and second.json()["code"] == "already_answered"
    assert _answer(owner_api, run["id"], 1, replace=True).json()["code"] == "nothing_to_change"
    assert _answer(owner_api, run["id"], 9).status_code == 404
    assert _answer(owner_api, run["id"], 0, learner_note="x" * 1001).status_code == 422
    with new_session() as db:
        assert db.query(Attempt).filter(Attempt.question_id == uuid.UUID(ids["question_id"])).count() == 2
    assert first.json()["items"][0]["answer"]["attempt_id"]


def test_change_answer_keeps_the_first_and_only_the_new_one_is_graded(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    ids = _two_due(owner_api, frozen)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    old = _answer(owner_api, run["id"], 0, answer_text="First try.", learner_note="Unsure").json()["items"][0]["answer"]
    changed = _answer(owner_api, run["id"], 0, answer_text="Second try.", replace=True)
    assert changed.status_code == 200, changed.text
    new = changed.json()["items"][0]["answer"]
    assert new["attempt_id"] != old["attempt_id"] and new["answer_text"] == "Second try."

    earlier = owner_api.get(f"/attempts/{old['attempt_id']}").json()
    assert earlier["status"] == "replaced" and earlier["answer_text"] == "First try."
    assert earlier["replaced_by_id"] == new["attempt_id"]
    waiting = owner_api.get("/answers/waiting").json()
    assert [i["attempt_id"] for i in waiting["items"]] == [new["attempt_id"]]
    answers = owner_api.get("/attempts", course_id=ids["course_id"]).json()
    assert old["attempt_id"] not in str(answers)

    grade = {"status": "final", "grade": 3, "confidence": "high", "feedback": "Good.", "evidence_refs": []}
    refused = conn.post(f"/attempts/{old['attempt_id']}/assessments", grade)
    assert refused.status_code == 409 and refused.json()["code"] == "answer_replaced"
    assert conn.post(f"/attempts/{new['attempt_id']}/assessments", grade).status_code == 200
    locked = _answer(owner_api, run["id"], 0, answer_text="Third try.", replace=True)
    assert locked.status_code == 409 and locked.json()["code"] == "answer_locked"
    graded = owner_api.get(f"/reviews/runs/{run['id']}").json()["items"][0]["answer"]
    assert (graded["grade"], graded["can_change"]) == (3, False)


def test_the_note_reaches_the_assistant_apart_from_the_answer(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    ids = _two_due(owner_api, frozen)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    attempt_id = _answer(owner_api, run["id"], 0, learner_note="We only covered this in the lab.").json()["items"][0][
        "answer"
    ]["attempt_id"]
    for_grading = conn.get(f"/attempts/{attempt_id}").json()
    assert for_grading["learner_note"] == "We only covered this in the lab."
    assert "never" in for_grading["learner_note_hint"] and for_grading["answer_text"] == "My answer."
    assert conn.get("/answers-to-grade").json()["items"][0]["learner_note"] == "We only covered this in the lab."
    plain = _answer(owner_api, run["id"], 1).json()["items"][1]["answer"]["attempt_id"]
    assert "learner_note_hint" not in conn.get(f"/attempts/{plain}").json()


def test_a_concept_with_only_a_multiple_choice_question_is_checked_at_once(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    with new_session() as db:
        question = db.get(Question, uuid.UUID(ids["second_question_id"]))
        assert question is not None
        question.question_type = "mcq"
        question.options = [{"key": "A", "text": "Cytoplasm"}, {"key": "B", "text": "Mitochondria"}]
        question.rubric = {**question.rubric, "correct_option": "B"}
        db.commit()
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    item = run["items"][1]
    assert item["question_type"] == "mcq" and item["options"] == [
        {"key": "A", "text": "Cytoplasm"},
        {"key": "B", "text": "Mitochondria"},
    ]
    assert "correct_option" not in str(item)
    wrong = _answer(owner_api, run["id"], 1, option="Z")
    assert wrong.status_code == 422 and wrong.json()["code"] == "invalid_option"

    checked = _answer(owner_api, run["id"], 1, option="B").json()["items"][1]["answer"]
    # recognition counts as Partial in a review, never more; checked by RecallSpring, no model
    assert (checked["grade"], checked["evaluator_kind"], checked["status"]) == (2, "deterministic", "evaluated")
    assert checked["selected_option"] == "B" and checked["correct_option"] == "B" and checked["can_change"] is False
    assert checked["feedback"].startswith("Correct")
    assert owner_api.get("/answers/waiting").json()["total"] == 0


def test_a_guess_never_counts_as_known(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    with new_session() as db:
        question = db.get(Question, uuid.UUID(ids["second_question_id"]))
        assert question is not None
        question.question_type = "mcq"
        question.options = [{"key": "A", "text": "Cytoplasm"}, {"key": "B", "text": "Mitochondria"}]
        question.rubric = {**question.rubric, "correct_option": "B"}
        db.commit()
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    guessed = _answer(owner_api, run["id"], 1, option="B", guessing=True).json()["items"][1]["answer"]
    assert guessed["guessing"] is True and "guess" in guessed["feedback"]
    attempt = owner_api.get(f"/attempts/{guessed['attempt_id']}").json()
    assert attempt["assessments"][0]["confidence"] == "low"


def test_ending_leaves_the_rest_due_and_a_new_review_asks_it(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    _answer(owner_api, run["id"], 0)
    ended = owner_api.post(f"/reviews/runs/{run['id']}/end")
    assert ended.status_code == 200 and ended.json()["end_reason"] == "ended"
    late = _answer(owner_api, run["id"], 1)
    assert late.status_code == 409 and late.json()["code"] == "review_ended"
    # Change answer still works on an answer that waits for a grade
    assert _answer(owner_api, run["id"], 0, answer_text="Better.", replace=True).status_code == 200
    nxt = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()
    assert nxt["started"] is True and nxt["run"]["id"] != run["id"]
    assert [i["term"] for i in nxt["run"]["items"]] == ["Krebs cycle"]


def test_a_review_not_continued_for_3_days_expires(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    _answer(owner_api, run["id"], 0)
    frozen.advance(days=3, minutes=1)
    assert owner_api.get("/reviews/runs").json()["items"] == []
    assert owner_api.get(f"/reviews/runs/{run['id']}").json()["end_reason"] == "expired"
    stale = _answer(owner_api, run["id"], 1)
    assert stale.status_code == 409 and stale.json()["code"] == "review_expired"
    nxt = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()
    assert nxt["started"] is True and nxt["run"]["id"] != run["id"]
    assert owner_api.get(f"/reviews/runs/{run['id']}").json()["end_reason"] == "expired"


def test_another_learner_cannot_see_or_answer_a_review(owner_api: Api, frozen: FrozenClock) -> None:
    ids = _two_due(owner_api, frozen)
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    make_user("intruder")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        assert other.login("intruder").status_code == 200
        assert other.get(f"/reviews/runs/{run['id']}").status_code == 404
        assert _answer(other, run["id"], 0).status_code == 404
        assert other.post(f"/reviews/runs/{run['id']}/end").status_code == 404
        assert other.post("/reviews/runs", {"course_id": ids["course_id"]}).status_code == 404
        assert other.get("/reviews/runs").json()["items"] == []
