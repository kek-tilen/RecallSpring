"""Grading with the learner's own Claude key (migration 0048, 2026-11-29), against a fake Claude API.

The same rules as for Azure OpenAI: the answer is saved first, only a key that passed the test is kept, the limit is
checked before each call, and nothing is sent to another model or provider; a refusal leaves the answer waiting."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from sqlalchemy import select

from recallspring_api.ai import anthropic_api
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.models import AiUsageLedger, Assessment, Attempt
from recallspring_api.services import grading

from .conftest import Api

KEY = "sk-ant-THIS-IS-SECRET-4Lk8"
FOUNDRY = "https://my-foundry.services.ai.azure.com/anthropic"


class FakeClaude:
    """Answers like the Messages API; ``plan`` names what the next calls return."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.plan: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        step = self.plan.pop(0) if self.plan else "ok"
        model = json.loads(request.content)["model"]
        if step == "no_credit":
            return httpx2.Response(
                400,
                json={
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": "Your credit balance is too low."},
                },
            )
        grade = {
            "status": "final",
            "grade": 3,
            "feedback": "Good: you name where glycolysis happens.",
            "confidence": "medium",
            "evidence_refs": [],
            "strengths": ["location"],
            "gaps": [],
            "remediation": None,
        }
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [] if step == "refusal" else [{"type": "text", "text": json.dumps(grade)}],
                "stop_reason": "refusal" if step == "refusal" else "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1500, "output_tokens": 700},
            },
        )

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[FakeClaude]:
    fake = FakeClaude()
    monkeypatch.setattr(get_settings(), "secrets_dir", tmp_path / "secrets")
    monkeypatch.setattr(anthropic_api, "TRANSPORT", httpx2.MockTransport(fake))
    monkeypatch.setattr(grading, "RETRY_DELAYS", (0.0, 0.0))
    yield fake


def _set_up(api: Api, **extra: Any) -> Any:
    body = {"provider": "anthropic_api", "model": "claude-haiku-5-5", "api_key": KEY, "monthly_limit_usd": 5, **extra}
    return api.put("/settings/grading", body)


def _ledger() -> list[AiUsageLedger]:
    with new_session() as db:
        return list(db.scalars(select(AiUsageLedger).order_by(AiUsageLedger.created_at)))


def test_claude_is_set_up_with_the_key_and_the_model_only(owner_api: Api, claude: FakeClaude) -> None:
    r = _set_up(owner_api, base_url="https://elsewhere.example/v1")  # an address is ignored for Anthropic
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["provider"] == "anthropic_api" and view["provider_label"] == "Claude (Anthropic)"
    assert view["base_url"] == "https://api.anthropic.com" and view["key_hint"] == "4Lk8"
    assert (view["price_in_per_mtok"], view["price_out_per_mtok"]) == (0.1, 0.5)  # Anthropic's list price
    (model,) = view["models"]
    assert model["effort"] == "low"
    assert KEY not in r.text
    sent = claude.requests[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    body = claude.bodies()[0]
    assert body["max_tokens"] == 8000 and body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"


def test_foundry_needs_its_own_address_and_a_key(owner_api: Api, claude: FakeClaude) -> None:
    r = _set_up(owner_api, provider="foundry_anthropic", base_url="https://my-res.openai.azure.com")
    assert r.status_code == 422 and r.json()["code"] == "grading_url_refused"
    r = _set_up(owner_api, provider="foundry_anthropic", base_url=FOUNDRY, api_key=None)
    assert r.status_code == 422 and r.json()["code"] == "grading_key_missing"
    assert claude.requests == []  # nothing was sent
    r = _set_up(owner_api, provider="foundry_anthropic", base_url=f"{FOUNDRY}/v1/messages")
    assert r.status_code == 200, r.text
    assert r.json()["base_url"] == FOUNDRY and r.json()["provider_label"] == "Claude in Microsoft Foundry"
    assert str(claude.requests[0].url) == f"{FOUNDRY}/v1/messages" and claude.requests[0].headers["api-key"] == KEY


def test_an_answer_is_graded_with_claude_and_costs_its_tokens(owner_api: Api, claude: FakeClaude) -> None:
    _set_up(owner_api, mode="right_away")
    ids = owner_api.course_with_question()
    r = owner_api.answer(ids["question_id"], text="Glycolysis runs in the cytoplasm.")
    assert r.status_code == 201 and r.json()["status"] == "saved_awaiting_evaluation"
    attempt = owner_api.get(f"/attempts/{r.json()['attempt_id']}").json()
    assert attempt["status"] == "evaluated"
    (assessment,) = attempt["assessments"]
    assert assessment["provider"] == "anthropic_api" and assessment["model"] == "claude-haiku-5-5"
    assert "Glycolysis runs in the cytoplasm." in claude.bodies()[-1]["messages"][0]["content"]
    entry = _ledger()[-1]
    assert (entry.task, entry.outcome, entry.input_tokens, entry.output_tokens) == ("evaluation", "ok", 1500, 700)
    assert entry.cost_usd == Decimal("0.0005")  # 1500 × 0.10 + 700 × 0.50 per million


def test_thinking_is_chosen_per_model_and_only_for_claude(owner_api: Api, claude: FakeClaude) -> None:
    view = _set_up(owner_api, mode="when_asked").json()
    model_id = view["models"][0]["id"]
    r = owner_api.patch(f"/settings/grading/models/{model_id}", {"effort": "high"})
    assert r.status_code == 200, r.text
    assert r.json()["models"][0]["effort"] == "high"
    assert owner_api.patch(f"/settings/grading/models/{model_id}", {"effort": "max"}).status_code == 422
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert owner_api.post(f"/attempts/{attempt_id}/evaluate").status_code in (200, 201)
    assert claude.bodies()[-1]["output_config"]["effort"] == "high"


def test_a_declined_answer_waits_and_the_key_keeps_working(owner_api: Api, claude: FakeClaude) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    calls = len(claude.requests)
    claude.plan = ["refusal"]
    r = owner_api.post(f"/attempts/{attempt_id}/evaluate")
    assert r.status_code == 503 and r.json()["details"]["reason"] == "ai_declined"
    assert r.json()["message"].startswith("Claude declined to grade this answer.")
    assert len(claude.requests) == calls + 1  # not retried, never sent to another model
    with new_session() as db:
        stored = db.get(Attempt, uuid.UUID(attempt_id))
        assert stored is not None and stored.status == "saved_awaiting_evaluation"
        assert db.scalar(select(Assessment.id)) is None
    view = owner_api.get("/settings/grading").json()
    assert view["state"] == "working"
    entry = _ledger()[-1]
    assert entry.outcome == "failed" and entry.output_tokens == 700 and entry.cost_usd > 0  # billed


def test_no_credit_at_anthropic_stops_grading_with_its_reason(owner_api: Api, claude: FakeClaude) -> None:
    _set_up(owner_api, mode="when_asked")
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    claude.plan = ["no_credit"]
    r = owner_api.post(f"/attempts/{attempt_id}/evaluate")
    assert r.status_code == 503 and r.json()["details"]["reason"] == "ai_provider_quota"
    view = owner_api.get("/settings/grading").json()
    assert view["state"] == "not_working" and "console.anthropic.com" in view["reason"]
    assert "too low" not in json.dumps(view)  # the provider's own message is not kept
