"""Facts, putting a review off and the exam-day warm-up in an assistant's chat (2026-12-06): the same checks and
schedules as in the app, the learner's answers saved first and marked as coming from the chat, and the learner's own
call on anything that is not clear-cut."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, FactAnswer

from .conftest import Api, ConnectorApi, FrozenClock, make_user
from .test_facts import _course_with_sections
from .test_warm_up import _setup


def _other() -> Api:
    make_user("other")
    client = TestClient(create_app())
    other = Api(client)
    assert other.login("other").status_code == 200
    return other


def test_facts_are_gone_through_in_the_chat(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    course, _, sections = _course_with_sections(owner_api, conn)
    facts = [
        {"prompt": "Default port of HTTPS?", "answer": "443", "source_refs": [sections[0]]},
        {"prompt": "What does DNS stand for?", "answer": "Domain Name System", "source_refs": [sections[1]]},
    ]
    assert conn.post("/facts", {"course_id": course, "facts": facts}).status_code == 201
    round_ = conn.get("/facts/round", course_id=course).json()
    by_prompt = {i["prompt"]: i for i in round_["items"]}
    assert by_prompt["Default port of HTTPS?"]["new"] is True and by_prompt["Default port of HTTPS?"]["answer"] == "443"
    https, dns = by_prompt["Default port of HTTPS?"]["fact_id"], by_prompt["What does DNS stand for?"]["fact_id"]

    right = conn.post(f"/facts/{https}/answers", {"text": "443"})
    assert right.status_code == 201, right.text
    assert right.json()["result"] == "right" and right.json()["decided"] is True and right.json()["mode"] == "chat"
    # A close answer waits for the learner's own call, sent once.
    close = conn.post(f"/facts/{dns}/answers", {"text": "Domain name sistem"}).json()
    assert close["result"] == "close" and close["decided"] is False
    key = str(uuid.uuid4())
    decided = conn.post(f"/facts/answers/{close['answer_id']}/decision", {"decision": "right"}, key=key)
    assert decided.status_code == 200 and decided.json()["passed"] is True
    again = conn.post(f"/facts/answers/{close['answer_id']}/decision", {"decision": "right"}, key=key)
    assert again.json() == decided.json()
    changed = conn.post(f"/facts/answers/{close['answer_id']}/decision", {"decision": "wrong"})
    assert changed.status_code == 409
    shown = conn.post(f"/facts/{https}/answers", {"shown": True, "text": "ignored"}).json()
    assert shown["mode"] == "shown" and shown["written"] == "" and shown["decided"] is False
    assert conn.post(f"/facts/{https}/answers", {"text": "x" * 301}).status_code == 422
    assert conn.post(f"/facts/{https}/answers", {"text": "443", "mode": "typed"}).status_code == 422
    with new_session() as db:
        rows = db.query(FactAnswer).order_by(FactAnswer.answered_at).all()
        assert [(a.mode, a.answer_text) for a in rows] == [
            ("chat", "443"),
            ("chat", "Domain name sistem"),
            ("shown", ""),
        ]  # saved as written, marked as from the chat

    # Another learner's facts and answers are not found.
    other = _other()
    foreign = other.post("/courses", {"title": "Theirs"}).json()["id"]
    assert conn.get("/facts/round", course_id=foreign).status_code == 404


def test_a_review_is_put_off_only_for_the_learners_own_scheduled_concepts(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    ids = _setup(owner_api, conn, {"Solid": 3, "Never": None})
    solid, never = ids["concepts"]["Solid"], ids["concepts"]["Never"]
    r = conn.post(f"/reviews/{solid}/defer", {"days": 3, "reason": "weekend"})
    assert r.status_code == 200, r.text
    assert r.json()["deferred_days"] == 3 and r.json()["term"] == "Solid"
    with new_session() as db:
        logged = db.query(AuditEvent).filter(AuditEvent.action == "review.defer").one()
        assert logged.details == {"days": 3, "origin": "connector"}
    assert conn.post(f"/reviews/{never}/defer", {"days": 1}).json()["code"] == "not_scheduled"
    assert conn.post(f"/reviews/{solid}/defer", {"days": 31}).status_code == 422
    assert conn.post(f"/reviews/{uuid.uuid4()}/defer", {"days": 1}).status_code == 404


def test_the_warm_up_questions_come_to_the_chat_on_the_exam_day(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    ids = _setup(owner_api, conn, {"Partial": 2, "Solid": 3, "Transfer": 4})
    early = conn.get(f"/targets/{ids['target']}/warm-up")
    assert early.status_code == 409 and early.json()["code"] == "not_exam_day"
    frozen.advance(days=2)  # the exam is today
    chat = conn.get(f"/targets/{ids['target']}/warm-up").json()
    assert chat["in_the_app"] is None
    assert {q["term"] for q in chat["questions"]} == {"Partial", "Solid"}
    assert all(q["question_id"] == ids["questions"][q["term"]] for q in chat["questions"])
    assert not any("rubric" in q or "expected_points" in q for q in chat["questions"])
    # Started in the app: the chat gets the same questions and sees which are answered.
    run = owner_api.post("/reviews/warm-up", {"target_id": ids["target"]}).json()["run"]
    first = run["items"][0]
    body = {"client_request_id": str(uuid.uuid4()), "kind": "answer", "answer_text": "My answer."}
    assert owner_api.post(f"/reviews/runs/{run['id']}/items/0/answer", body).status_code in (200, 201)
    chat = conn.get(f"/targets/{ids['target']}/warm-up").json()
    assert chat["in_the_app"] == {"run_id": run["id"], "ended": False}
    assert [(q["term"], q["answered_in_the_app"]) for q in chat["questions"]][0] == (first["term"], True)
    assert conn.get(f"/targets/{uuid.uuid4()}/warm-up").status_code == 404
