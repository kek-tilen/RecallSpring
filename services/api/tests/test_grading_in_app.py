"""Grading in the app with the learner's own key (migration 0046, 2026-11-29), against a fake Azure OpenAI.

The answer is saved before the model sees it; a key is kept only after a test that worked and is never shown again;
the monthly limit is checked before every call; nothing switches to another provider; only answers typed in
RecallSpring are graded on save."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api.ai import keys, openai_compat
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import (
    AiGradingSettings,
    AiUsageLedger,
    Assessment,
    Attempt,
    AuditEvent,
    LearningEvent,
)
from recallspring_api.services import grading

from .conftest import Api, FrozenClock, make_user

KEY = "azure-key-THIS-IS-SECRET-7c1e"
ENDPOINT = "https://my-res.openai.azure.com"
REPORTED = "gpt-5-mini-2025-08-07"


class FakeAzure:
    """Answers like Azure OpenAI's v1 chat completions; ``plan`` is a list of status codes for the next calls."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.plan: list[int] = []
        self.grade = 3

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.plan.pop(0) if self.plan else 200
        if status == 401:
            return httpx.Response(401, json={"error": {"code": "401", "message": "Access denied"}})
        if status == 299:  # a billed reply that is not JSON
            return httpx.Response(
                200,
                json={
                    "model": REPORTED,
                    "choices": [{"finish_reason": "stop", "message": {"content": "Sorry, no JSON."}}],
                    "usage": {"prompt_tokens": 1500, "completion_tokens": 400},
                },
            )
        if status != 200:
            return httpx.Response(status, json={"error": {"code": "rate_limit_exceeded"}})
        content = {
            "status": "final",
            "grade": self.grade,
            "feedback": "Good: you name where glycolysis happens.",
            "confidence": "medium",
            "evidence_refs": [],
            "strengths": ["location"],
            "gaps": [],
            "remediation": None,
        }
        return httpx.Response(
            200,
            json={
                "model": REPORTED,
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}],
                "usage": {"prompt_tokens": 1500, "completion_tokens": 400},
            },
        )

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def azure(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[FakeAzure]:
    fake = FakeAzure()
    monkeypatch.setattr(get_settings(), "secrets_dir", tmp_path / "secrets")  # each test its own key files
    monkeypatch.setattr(openai_compat, "TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setattr(grading, "RETRY_DELAYS", (0.0, 0.0))
    yield fake


def _set_up(api: Api, **extra: Any) -> Any:
    body = {
        "provider": "azure_openai",
        "base_url": ENDPOINT,
        "model": "recallspring-grading",
        "api_key": KEY,
        "monthly_limit_usd": 5,
        **extra,
    }
    return api.put("/settings/grading", body)


def _ledger(user_id: Any = None) -> list[AiUsageLedger]:
    with new_session() as db:
        q = select(AiUsageLedger).order_by(AiUsageLedger.created_at)
        return list(db.scalars(q.where(AiUsageLedger.user_id == user_id) if user_id else q))


def _attempt(attempt_id: str) -> Attempt:
    with new_session() as db:
        row = db.get(Attempt, uuid.UUID(attempt_id))
        assert row is not None
        return row


def test_setting_up_tests_the_key_first_and_never_shows_it_again(owner_api: Api, azure: FakeAzure) -> None:
    r = _set_up(owner_api)
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["configured"] and view["state"] == "working" and view["key_hint"] == "7c1e" and view["has_key"]
    assert view["reported_model"] == REPORTED and view["mode"] == "when_asked"  # never set for them
    # the price of the model Azure reported, from the list
    assert (view["price_in_per_mtok"], view["price_out_per_mtok"]) == (0.25, 2.0)
    assert KEY not in r.text and KEY not in owner_api.get("/settings/grading").text
    # the test went to the deployment, with the key in the api-key header
    assert str(azure.requests[0].url) == f"{ENDPOINT}/openai/v1/chat/completions"
    assert azure.requests[0].headers["api-key"] == KEY and azure.bodies()[0]["model"] == "recallspring-grading"
    # stored encrypted in the secrets folder, not in the database or the audit
    # one file for the connection, and the same key under the old name for a rollback (2026-11-29)
    files = list(get_settings().secrets_dir.glob("grading-*.age"))
    assert len(files) == 2 and all(KEY.encode() not in f.read_bytes() for f in files)
    with new_session() as db:
        audits = db.scalars(select(AuditEvent).where(AuditEvent.action.like("ai.grading%"))).all()
        assert [a.action for a in audits] == ["ai.grading_key_added"]
        assert KEY not in json.dumps([a.details for a in audits])
    assert [(e.task, e.outcome) for e in _ledger()] == [("test", "ok")]


def test_a_key_that_fails_the_test_is_not_kept(owner_api: Api, azure: FakeAzure) -> None:
    azure.plan = [401]
    r = _set_up(owner_api)
    assert r.status_code == 422 and r.json()["code"] == "grading_test_failed"
    assert r.json()["details"]["reason"] == "ai_key_rejected" and KEY not in r.text
    assert owner_api.get("/settings/grading").json()["configured"] is False
    assert not list(get_settings().secrets_dir.glob("grading-*.age"))
    assert _ledger() == []  # refused, so not billed


def test_a_billed_test_that_failed_counts_towards_the_limit(owner_api: Api, azure: FakeAzure) -> None:
    azure.plan = [299]
    r = _set_up(owner_api)
    assert r.status_code == 422 and r.json()["details"]["reason"] == "ai_invalid_output"
    [entry] = _ledger()
    assert (entry.task, entry.outcome, entry.error_code) == ("test", "failed", "ai_invalid_output")
    assert (entry.input_tokens, entry.output_tokens, entry.model) == (1500, 400, REPORTED)
    assert entry.cost_usd == Decimal("0.001175")  # at the list price of the reported model


def test_an_unknown_model_needs_a_price(owner_api: Api, azure: FakeAzure, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grading, "PRICES", {})
    r = _set_up(owner_api)
    assert r.status_code == 422 and r.json()["code"] == "grading_price_missing"
    assert r.json()["details"]["reported_model"] == REPORTED
    # the test was billed: its tokens are in the ledger, with no cost until there is a price
    [first] = _ledger()
    assert (first.outcome, first.error_code, first.input_tokens, first.cost_usd) == (
        "failed",
        "price_missing",
        1500,
        Decimal(0),
    )
    r = _set_up(owner_api, price_in_per_mtok=0.3, price_out_per_mtok=2.4)
    assert r.status_code == 200 and r.json()["price_out_per_mtok"] == 2.4
    # both tests now cost 1500 in and 400 out at the price entered
    assert [e.cost_usd for e in _ledger()] == [Decimal("0.001410"), Decimal("0.001410")]
    assert r.json()["month_spent_usd"] == pytest.approx(0.00282)


def test_a_saved_key_is_never_sent_to_a_new_address(owner_api: Api, azure: FakeAzure) -> None:
    assert _set_up(owner_api).status_code == 200
    sent = len(azure.requests)
    # the model can change with the saved key
    assert _set_up(owner_api, api_key=None, model="other-deployment").status_code == 200
    # another address needs the key pasted again, and nothing is sent there
    r = _set_up(owner_api, api_key=None, base_url="https://elsewhere.openai.azure.com")
    assert r.status_code == 422 and r.json()["code"] == "grading_key_missing"
    assert len(azure.requests) == sent + 1


def test_right_away_grades_an_answer_after_it_is_saved(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")
    ids = owner_api.course_with_question()
    r = owner_api.answer(ids["question_id"], text="Glycolysis runs in the cytoplasm.")
    assert r.status_code == 201 and r.json()["status"] == "saved_awaiting_evaluation"  # saved first
    attempt = owner_api.get(f"/attempts/{r.json()['attempt_id']}").json()
    assert attempt["status"] == "evaluated"
    (assessment,) = attempt["assessments"]
    assert assessment["provider"] == "azure_openai" and assessment["model"] == REPORTED
    assert assessment["grade"] == 3 and not assessment["simulated"]
    # the grading request carried the answer and the question, and nothing switched provider
    grading_body = azure.bodies()[-1]
    assert "Glycolysis runs in the cytoplasm." in grading_body["messages"][1]["content"]
    entry = _ledger()[-1]
    assert (entry.task, entry.outcome, entry.input_tokens, entry.output_tokens) == ("evaluation", "ok", 1500, 400)
    assert entry.cost_usd == Decimal("0.001175")  # 1500 × 0.25 + 400 × 2.00 per million
    view = owner_api.get("/settings/grading").json()
    assert view["month_spent_usd"] > 0 and view["per_answer_usd"] == pytest.approx(0.001175)


def test_when_asked_answers_wait_until_the_learner_grades_them(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    calls = len(azure.requests)
    assert _attempt(attempt_id).status == "saved_awaiting_evaluation" and len(azure.requests) == calls
    (item,) = owner_api.get("/answers/waiting").json()["items"]
    assert item["in_app"] is True and item["status"] == "saved_awaiting_evaluation"
    r = owner_api.post("/grading/grade", {"attempt_ids": [attempt_id]})
    assert r.status_code == 202 and r.json()["queued"] == 1
    assert _attempt(attempt_id).status == "evaluated"


def test_the_monthly_limit_stops_a_call_before_it_is_sent(owner_api: Api, azure: FakeAzure) -> None:
    # at $5 per million output tokens the largest answer (4000 tokens) alone costs $0.02
    _set_up(owner_api, mode="when_asked", price_in_per_mtok=1, price_out_per_mtok=5)
    assert owner_api.put("/settings/grading/options", {"monthly_limit_usd": 0.001}).status_code == 422
    assert owner_api.put("/settings/grading/options", {"monthly_limit_usd": 0.01}).status_code == 200
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    calls = len(azure.requests)
    r = owner_api.post(f"/attempts/{attempt_id}/evaluate")
    assert r.status_code == 409 and r.json()["code"] == "grading_limit_reached"
    assert len(azure.requests) == calls  # never sent
    stored = _attempt(attempt_id)
    assert stored.status == "saved_awaiting_evaluation" and stored.last_evaluation_error == "grading_limit_reached"
    assert [e.task for e in _ledger()] == ["test"]


def test_a_rejected_key_leaves_the_answer_waiting_and_marks_the_key(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    azure.plan = [401]
    r = owner_api.post(f"/attempts/{attempt_id}/evaluate")
    assert r.status_code == 503 and r.json()["details"]["reason"] == "ai_key_rejected"
    assert _attempt(attempt_id).status == "saved_awaiting_evaluation"
    view = owner_api.get("/settings/grading").json()
    assert view["state"] == "not_working" and view["last_error"] == "ai_key_rejected" and view["reason"]
    entry = _ledger()[-1]
    assert entry.outcome == "failed" and entry.cost_usd == 0  # a refused request costs nothing
    with new_session() as db:
        assert db.scalar(select(Assessment.id)) is None


def test_a_busy_provider_is_tried_three_times_in_all(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    before = len(azure.requests)
    azure.plan = [429, 503]
    r = owner_api.post(f"/attempts/{attempt_id}/evaluate")
    assert r.status_code == 200 and r.json()["status"] == "evaluated"
    assert len(azure.requests) - before == 3
    azure.plan = [429, 429, 429]
    other = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    r = owner_api.post(f"/attempts/{other}/evaluate")
    assert r.status_code == 503 and r.json()["details"]["reason"] == "ai_busy"


def test_review_now_grades_each_answer_as_it_is_saved(owner_api: Api, azure: FakeAzure, frozen: FrozenClock) -> None:
    ids = owner_api.course_with_question()
    owner_api.answer(ids["question_id"], kind="dont_know", text="")
    frozen.advance(days=1)
    _set_up(owner_api, mode="right_away")
    run = owner_api.post("/reviews/runs", {"course_id": ids["course_id"]}).json()["run"]
    body = {"client_request_id": str(uuid.uuid4()), "kind": "answer", "answer_text": "In the cytoplasm."}
    assert owner_api.post(f"/reviews/runs/{run['id']}/items/0/answer", body).status_code == 200
    item = owner_api.get(f"/reviews/runs/{run['id']}").json()["items"][0]
    assert item["answer"]["status"] == "evaluated" and item["answer"]["provider"] == "azure_openai"
    assert item["answer"]["model"] == REPORTED and item["answer"]["grade"] == 3


def test_answers_given_through_an_assistant_are_left_to_it(owner_api: Api, azure: FakeAzure, conn: Any) -> None:
    _set_up(owner_api)
    ids = owner_api.course_with_question()
    calls = len(azure.requests)
    r = conn.post(
        "/attempts",
        {
            "question_id": ids["question_id"],
            "client_request_id": str(uuid.uuid4()),
            "kind": "answer",
            "answer_text": "In the cytoplasm.",
            "captured_via": "answer_form",
        },
    )
    assert r.status_code in (200, 201), r.text
    with new_session() as db:
        attempt = db.scalars(select(Attempt).where(Attempt.captured_via != "app_ui")).one()
        assert attempt.status == "saved_awaiting_evaluation" and not grading.in_app(attempt)
    assert len(azure.requests) == calls
    r = owner_api.post("/grading/grade", {"attempt_ids": [str(attempt.id)]})
    assert r.json() == {"queued": 0, "skipped": 1, "has_key": True}


def test_another_learner_cannot_use_or_see_the_key(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    make_user("mallory")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        other.login("mallory")
        assert other.get("/settings/grading").json()["configured"] is False
        r = other.post("/grading/grade", {"attempt_ids": [attempt_id]})
        assert r.status_code == 409 and r.json()["code"] == "grading_not_set_up"
        assert other.post(f"/attempts/{attempt_id}/evaluate").status_code in (404, 409)
    assert _attempt(attempt_id).status == "saved_awaiting_evaluation"


def test_removing_the_key_deletes_it_and_keeps_the_grades(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert _attempt(attempt_id).status == "evaluated"
    r = owner_api.post("/settings/grading/remove")
    assert r.status_code == 200 and r.json()["configured"] is False
    assert not list(get_settings().secrets_dir.glob("grading-*.age"))
    with new_session() as db:
        assert db.scalar(select(AiGradingSettings.user_id)) is None
        assert db.scalar(select(Assessment.provider)) == "azure_openai"
    assert keys.load(_attempt(attempt_id).user_id) is None


# ----------------------------------------------------------------------------- several models (2026-11-29)


def _add_sol(api: Api) -> str:
    r = api.post(
        "/settings/grading/models", {"model": "recallspring-sol", "price_in_per_mtok": 1.25, "price_out_per_mtok": 10}
    )
    assert r.status_code == 200, r.text
    return next(m["id"] for m in r.json()["models"] if m["model"] == "recallspring-sol")


def test_the_first_model_is_the_default_and_another_is_tested_before_it_is_added(
    owner_api: Api, azure: FakeAzure
) -> None:
    view = _set_up(owner_api).json()
    assert [(m["model"], m["is_default"]) for m in view["models"]] == [("recallspring-grading", True)]
    assert view["default_model_id"] == view["models"][0]["id"]
    azure.plan = [404]
    r = owner_api.post("/settings/grading/models", {"model": "no-such-deployment"})
    assert r.status_code == 422 and r.json()["details"]["reason"] == "ai_model_not_found"
    sol = _add_sol(owner_api)
    assert azure.bodies()[-1]["model"] == "recallspring-sol"  # tested at the same endpoint, with the same key
    assert azure.requests[-1].headers["api-key"] == KEY
    r = owner_api.post("/settings/grading/models", {"model": "recallspring-sol"})
    assert r.status_code == 409 and r.json()["code"] == "grading_model_exists"
    with new_session() as db:
        actions = [a.action for a in db.scalars(select(AuditEvent).where(AuditEvent.action.like("ai.grading%")))]
        assert "ai.grading_model_added" in actions
    # the default cannot be removed; another can, and its grades would stay
    default_id = owner_api.get("/settings/grading").json()["default_model_id"]
    r = owner_api.post(f"/settings/grading/models/{default_id}/remove")
    assert r.status_code == 409 and r.json()["code"] == "grading_model_is_default"
    assert owner_api.post(f"/settings/grading/models/{sol}/remove").status_code == 200
    assert len(owner_api.get("/settings/grading").json()["models"]) == 1


def test_harder_questions_go_to_the_model_chosen_for_them(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")  # right away
    sol = _add_sol(owner_api)
    r = owner_api.put("/settings/grading/options", {"harder_model_id": sol})
    assert r.status_code == 200 and r.json()["harder_model_id"] == sol
    ids = owner_api.course_with_question()  # a Bloom 4 question
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert _attempt(attempt_id).status == "evaluated"
    assert azure.bodies()[-1]["model"] == "recallspring-sol"
    ledger = [e for e in _ledger() if e.task == "evaluation"]
    # 1500 in, 400 out at Sol's prices
    assert ledger[0].cost_usd == Decimal("0.005875")
    # the rule off: the default grades again
    assert owner_api.put("/settings/grading/options", {"harder_model_id": None}).json()["harder_model_id"] is None
    owner_api.answer(ids["question_id"])
    assert azure.bodies()[-1]["model"] == "recallspring-grading"
    # the default cannot also be the model for harder questions
    default_id = owner_api.get("/settings/grading").json()["default_model_id"]
    r = owner_api.put("/settings/grading/options", {"harder_model_id": default_id})
    assert r.status_code == 422


def test_making_another_model_the_default_keeps_the_settings_in_step(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api)
    sol = _add_sol(owner_api)
    owner_api.put("/settings/grading/options", {"harder_model_id": sol})
    r = owner_api.patch(f"/settings/grading/models/{sol}", {"make_default": True})
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["default_model_id"] == sol and view["harder_model_id"] is None
    assert view["model"] == "recallspring-sol" and view["price_out_per_mtok"] == 10.0
    with new_session() as db:
        row = db.scalar(select(AiGradingSettings))
        assert row is not None and row.model == "recallspring-sol"


def test_grade_again_with_another_model_keeps_the_earlier_grade(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")
    sol = _add_sol(owner_api)
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert _attempt(attempt_id).status == "evaluated"
    azure.grade = 4
    r = owner_api.post(f"/attempts/{attempt_id}/grade-again", {"model_id": sol})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["assessments"]) == 2 and body["status"] == "evaluated"
    newest = body["assessments"][-1]
    assert body["effective_assessment_id"] == newest["id"] and newest["grade"] == 4
    assert azure.bodies()[-1]["model"] == "recallspring-sol"
    with new_session() as db:
        rows = db.scalars(select(Assessment).order_by(Assessment.created_at)).all()
        assert rows[1].supersedes_id == rows[0].id
        events = db.scalars(select(LearningEvent).where(LearningEvent.event_type == "assessment.recorded")).all()
        assert [e.payload["again"] for e in events] == [False, True]
    # a failed second grade leaves the answer graded with the first one
    azure.plan = [401]
    r = owner_api.post(f"/attempts/{attempt_id}/grade-again", {"model_id": sol})
    assert r.status_code == 503
    assert _attempt(attempt_id).status == "evaluated"
    # Results › Answers: the newest grade and when it was given; the answer may be graded with the key
    rows = owner_api.get("/attempts").json()
    mine = next(x for x in rows if x["attempt_id"] == attempt_id)
    assert mine["grade"] == 4 and mine["grades"] == 2 and mine["in_app"] is True and mine["graded_at"]


def test_answers_given_through_an_assistant_cannot_be_graded_again_with_the_key(
    owner_api: Api, azure: FakeAzure, conn: Any
) -> None:
    _set_up(owner_api, mode="when_asked")
    sol = _add_sol(owner_api)
    ids = owner_api.course_with_question()
    r = conn.post(
        "/attempts",
        {
            "question_id": ids["question_id"],
            "client_request_id": str(uuid.uuid4()),
            "kind": "answer",
            "answer_text": "In the cytoplasm.",
            "captured_via": "answer_form",
        },
    )
    assert r.status_code in (200, 201), r.text
    attempt_id = owner_api.get("/attempts").json()[0]["attempt_id"]
    assert owner_api.get("/attempts").json()[0]["in_app"] is False
    r = owner_api.post(f"/attempts/{attempt_id}/grade-again", {"model_id": sol})
    assert r.status_code == 409 and r.json()["code"] == "not_graded_with_key"


def test_a_batch_that_stops_marks_the_answers_it_did_not_send(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    first = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    second = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    sent = len(azure.requests)
    azure.plan = [401]
    r = owner_api.post("/grading/grade", {"attempt_ids": [first, second]})
    assert r.status_code == 202 and r.json()["queued"] == 2
    assert len(azure.requests) == sent + 1  # the second was never sent
    assert _attempt(first).last_evaluation_error == "ai_key_rejected"
    assert _attempt(second).last_evaluation_error == "ai_key_rejected"
    assert _attempt(second).status == "saved_awaiting_evaluation"
    # sending them again clears the old reason first
    azure.plan = []
    owner_api.post("/grading/grade", {"attempt_ids": [first, second]})
    assert _attempt(first).status == "evaluated" and _attempt(second).status == "evaluated"


def test_answers_are_listed_by_their_latest_change(owner_api: Api, azure: FakeAzure, frozen: FrozenClock) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    older = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    frozen.advance(hours=1)
    newer = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert [x["attempt_id"] for x in owner_api.get("/attempts").json()][:2] == [newer, older]
    frozen.advance(hours=1)
    owner_api.post(f"/attempts/{older}/evaluate")
    assert [x["attempt_id"] for x in owner_api.get("/attempts").json()][:2] == [older, newer]


def test_a_simulation_answered_in_recallspring_is_graded_with_the_key(
    owner_api: Api, azure: FakeAzure, conn: Any
) -> None:
    """2026-12-04: the open answers of a simulation submitted on its page are graded with the key when asked; the
    points follow the grade."""
    _set_up(owner_api, mode="when_asked")
    owner_api.put("/settings/study", {"learn_first": False})
    cid = conn.post("/courses", {"title": "Markup languages"}).json()["id"]
    concept = conn.post(f"/courses/{cid}/concepts", {"concepts": [{"term": "XSD"}]}).json()["concepts"][0]["id"]
    item = {
        "type": "open",
        "prompt": 'Declare `year` as 1-5:\n\n```xml\n<xs:element name="year"/>\n```',
        "concept_ids": [concept],
        "expected_points": ["a restriction with min and max"],
        "points": 4,
    }
    qid = conn.post("/quizzes", {"course_id": cid, "title": "XSD", "items": [item]}).json()["quiz_id"]
    question = owner_api.post(f"/quizzes/{qid}/open", {}).json()["items"][0]["question_id"]
    calls = len(azure.requests)
    done = owner_api.post(
        f"/quizzes/{qid}/submit",
        {"client_request_id": str(uuid.uuid4()), "answers": [{"question_id": question, "text": "<xs:restriction/>"}]},
    )
    assert done.status_code == 200 and len(azure.requests) == calls  # "when asked": nothing sent yet
    (row,) = owner_api.get(f"/quizzes/{qid}").json()["items"]
    assert row["in_app"] is True and row["status"] == "saved_awaiting_evaluation" and row["earned"] is None
    r = owner_api.post("/grading/grade", {"attempt_ids": [row["attempt_id"]]})
    assert r.status_code == 202 and r.json()["queued"] == 1
    (row,) = owner_api.get(f"/quizzes/{qid}").json()["items"]
    assert row["grade"] == 3 and row["earned"] == 3.0 and row["status"] == "evaluated"
