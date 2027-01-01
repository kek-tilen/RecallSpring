"""Results search (2026-11-30): simulations and answers are searched and filtered on the server, a page at a time,
so a semester of results stays findable. Case and accents do not matter."""

from __future__ import annotations

import uuid

from .conftest import Api, ConnectorApi, FrozenClock
from .test_learning_first import course, mcq


def _quiz(
    conn: ConnectorApi, cid: str, title: str, concept: str, prompt: str = "Which?", mode: str = "practice"
) -> str:
    item = {**mcq(concept), "prompt": prompt}
    made = conn.post("/quizzes", {"course_id": cid, "title": title, "mode": mode, "items": [item]})
    assert made.status_code == 201, made.text
    return made.json()["quiz_id"]


def _submit(conn: ConnectorApi, qid: str, option: str) -> None:
    question = conn.get(f"/quizzes/{qid}").json()["items"][0]["question_id"]
    body = {"client_request_id": str(uuid.uuid4()), "answers": [{"question_id": question, "option": option}]}
    assert conn.post(f"/quizzes/{qid}/submit", body).status_code == 200


def test_simulations_come_ten_at_a_time_and_are_found_by_title_or_question(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    cid, ids = course(conn, ["Evidence"])
    concept = ids["Evidence"]
    conn.post("/concepts/known", {"concept_ids": [concept], "reason": "Covered in lectures."})
    for n in range(10):
        _quiz(conn, cid, f"Practice {n}", concept)
    rfc = _quiz(conn, cid, "DF-2", concept, prompt="Which source on the RFC 3227 list comes first?")
    accented = _quiz(conn, cid, "Rešitev naloge", concept)
    check = _quiz(conn, cid, "Check first", concept, mode="diagnostic")
    _submit(conn, rfc, "A")  # full points
    _submit(conn, accented, "B")  # none

    first = owner_api.post("/results/simulations", {}).json()
    assert (first["total"], len(first["items"])) == (13, 10)
    rest = owner_api.post("/results/simulations", {"offset": 10}).json()
    assert len(rest["items"]) == 3
    assert not {i["id"] for i in first["items"]} & {i["id"] for i in rest["items"]}

    found = owner_api.post("/results/simulations", {"query": "rfc 3227"}).json()
    assert [i["id"] for i in found["items"]] == [rfc]
    assert found["matches"] == {rfc: "Which source on the RFC 3227 list comes first?"}
    assert [i["id"] for i in owner_api.post("/results/simulations", {"query": "RESITEV"}).json()["items"]] == [accented]

    assert [i["id"] for i in owner_api.post("/results/simulations", {"kind": "diagnostic"}).json()["items"]] == [check]
    assert [i["id"] for i in owner_api.post("/results/simulations", {"score": "high"}).json()["items"]] == [rfc]
    assert [i["id"] for i in owner_api.post("/results/simulations", {"score": "low"}).json()["items"]] == [accented]

    frozen.advance(days=10)
    _quiz(conn, cid, "This week", concept)
    week = owner_api.post("/results/simulations", {"when": "7d"}).json()
    assert [i["title"] for i in week["items"]] == ["This week"]
    assert owner_api.post("/results/simulations", {"when": "1y"}).status_code == 422


def test_a_retake_stays_with_its_simulation_on_the_same_page(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    cid, ids = course(conn, ["Evidence"])
    conn.post("/concepts/known", {"concept_ids": [ids["Evidence"]], "reason": "Covered in lectures."})
    qid = _quiz(conn, cid, "Ports", ids["Evidence"])
    _submit(conn, qid, "B")
    frozen.advance(days=1)
    retake = owner_api.post(f"/quizzes/{qid}/retake", {"scope": "all"})
    assert retake.status_code == 201, retake.text
    page = owner_api.post("/results/simulations", {}).json()
    assert page["total"] == 1
    assert {i["id"] for i in page["items"]} == {qid, retake.json()["quiz_id"]}


def test_every_answer_can_be_found_not_only_the_latest(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    ids = owner_api.course_with_question()
    for n in range(24):
        assert owner_api.answer(ids["question_id"], text=f"Answer number {n}.").status_code == 201
    hash_id = owner_api.answer(ids["question_id"], text="A hash shows the copy was not changed.").json()["attempt_id"]

    page = owner_api.post("/results/answers", {}).json()
    assert (page["total"], len(page["items"])) == (25, 20)
    assert len(owner_api.post("/results/answers", {"offset": 20}).json()["items"]) == 5

    hashed = owner_api.post("/results/answers", {"query": "HASH"}).json()
    assert [r["attempt_id"] for r in hashed["items"]] == [hash_id]
    by_question = owner_api.post("/results/answers", {"query": "citric acid"}).json()
    assert by_question["total"] == 25

    waiting = owner_api.post("/results/answers", {"grade": "waiting"}).json()
    assert waiting["total"] == 25
    assert owner_api.post("/results/answers", {"grade": "low"}).json()["total"] == 0
    other = owner_api.post("/courses", {"title": "Other"}).json()
    assert owner_api.post("/results/answers", {"course_id": other["id"]}).json()["total"] == 0
    assert owner_api.post("/results/answers", {"course_id": str(uuid.uuid4())}).status_code == 404
