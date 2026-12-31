"""Several grading connections per learner (migration 0049, 2026-11-29), against fake OpenAI-compatible providers.

Each connection has its own address, key file and models; they share one monthly limit and one way of grading. Each
call goes through the chosen model's own connection; a failure marks only that connection; nothing is sent to another
connection by itself. The settings row and ``grading-<user>.age`` keep naming the default model's connection, for a
rollback."""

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
from recallspring_api.models import AiGradingConnection, AiGradingModel, AiGradingSettings, AiUsageLedger, AuditEvent
from recallspring_api.services import grading

from .conftest import Api, make_user
from .test_grading_in_app import KEY, FakeAzure, _attempt, _ledger, _set_up

OR_KEY = "sk-or-THIS-IS-SECRET-x7Pa"
OR_URL = "https://openrouter.ai/api/v1"
OR_MODEL = "mistralai/mistral-small"


@pytest.fixture
def azure(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[FakeAzure]:
    """One fake for every OpenAI-compatible address (Azure and OpenRouter here); its requests show where each went."""
    fake = FakeAzure()
    monkeypatch.setattr(get_settings(), "secrets_dir", tmp_path / "secrets")
    monkeypatch.setattr(openai_compat, "TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setattr(grading, "RETRY_DELAYS", (0.0, 0.0))
    yield fake


def _add_openrouter(api: Api, **extra: Any) -> Any:
    body = {
        "provider": "openai_compatible",
        "base_url": OR_URL,
        "model": OR_MODEL,
        "api_key": OR_KEY,
        "price_in_per_mtok": 0.1,
        "price_out_per_mtok": 0.3,
        **extra,
    }
    return api.post("/settings/grading/connections", body)


def _conn(view: dict[str, Any], provider: str) -> dict[str, Any]:
    return next(c for c in view["connections"] if c["provider"] == provider)


def _key_files() -> list[str]:
    return sorted(p.name for p in get_settings().secrets_dir.glob("grading-*.age"))


def _user_id(api: Api) -> uuid.UUID:
    with new_session() as db:
        row = db.scalar(select(AiGradingSettings))
        assert row is not None
        return row.user_id


def test_a_second_connection_is_tested_and_kept_apart(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")
    r = _add_openrouter(owner_api)
    assert r.status_code == 200, r.text
    view = r.json()
    assert OR_KEY not in r.text and KEY not in r.text
    assert [c["provider"] for c in view["connections"]] == ["azure_openai", "openai_compatible"]
    azure_c, other = _conn(view, "azure_openai"), _conn(view, "openai_compatible")
    assert azure_c["is_default"] and not other["is_default"]
    assert other["key_hint"] == "x7Pa" and other["has_key"] and other["state"] == "working"
    assert [m["model"] for m in other["models"]] == [OR_MODEL] and not other["models"][0]["is_default"]
    # the shared things stay: the default model, the limit, the mode
    assert view["model"] == "recallspring-grading" and view["provider"] == "azure_openai"
    assert view["monthly_limit_usd"] == 5.0 and view["mode"] == "right_away"
    assert len(view["models"]) == 2 and view["max_connections"] == grading.MAX_CONNECTIONS
    # tested at its own address with its own key, which is not the Azure one
    last = azure.requests[-1]
    assert str(last.url) == f"{OR_URL}/chat/completions"
    assert last.headers["authorization"] == f"Bearer {OR_KEY}" and "api-key" not in last.headers
    # one file per connection, plus the default's key under the old name (for a rollback)
    user = _user_id(owner_api)
    assert len(_key_files()) == 3
    assert keys.load(user) == KEY and keys.load(user, uuid.UUID(other["id"])) == OR_KEY
    with new_session() as db:
        actions = [a.action for a in db.scalars(select(AuditEvent).where(AuditEvent.action.like("ai.grading%")))]
        assert actions == ["ai.grading_key_added", "ai.grading_connection_added"]
        details = json.dumps([a.details for a in db.scalars(select(AuditEvent))])
        assert OR_KEY not in details and KEY not in details
    tests = [e for e in _ledger() if e.task == "test"]
    assert [str(e.connection_id) for e in tests] == [azure_c["id"], other["id"]]


def test_a_connection_needs_the_first_setup_and_a_new_address(owner_api: Api, azure: FakeAzure) -> None:
    r = _add_openrouter(owner_api)
    assert r.status_code == 409 and r.json()["code"] == "grading_not_set_up"
    r = owner_api.put(
        "/settings/grading", {"provider": "azure_openai", "base_url": "https://x.openai.azure.com", "model": "m"}
    )
    assert r.status_code == 422  # the first setup needs a limit (and a key)
    _set_up(owner_api)
    sent = len(azure.requests)
    r = owner_api.post(
        "/settings/grading/connections",
        {"provider": "azure_openai", "base_url": "https://my-res.openai.azure.com", "model": "other", "api_key": "k2"},
    )
    assert r.status_code == 409 and r.json()["code"] == "grading_connection_exists"
    assert "Add the model there" in r.json()["message"]
    assert len(azure.requests) == sent  # refused before anything was sent


def test_at_most_five_connections(owner_api: Api, azure: FakeAzure, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grading, "MAX_CONNECTIONS", 2)
    _set_up(owner_api)
    assert _add_openrouter(owner_api).status_code == 200
    r = _add_openrouter(owner_api, base_url="https://api.example.com/v1")
    assert r.status_code == 409 and r.json()["code"] == "grading_too_many_connections"


def test_each_answer_goes_through_its_models_connection(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")  # right away
    view = _add_openrouter(owner_api).json()
    mistral = _conn(view, "openai_compatible")["models"][0]["id"]
    r = owner_api.put("/settings/grading/options", {"harder_model_id": mistral})
    assert r.status_code == 200 and r.json()["harder_model_id"] == mistral
    ids = owner_api.course_with_question()  # a Bloom 4 question: the harder-question model
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert _attempt(attempt_id).status == "evaluated"
    last = azure.requests[-1]
    assert str(last.url).startswith(OR_URL) and last.headers["authorization"] == f"Bearer {OR_KEY}"
    assert azure.bodies()[-1]["model"] == OR_MODEL
    [entry] = [e for e in _ledger() if e.task == "evaluation"]
    assert str(entry.connection_id) == _conn(view, "openai_compatible")["id"]
    assert entry.cost_usd == Decimal("0.000270")  # 1500 in, 400 out at its own prices
    month = owner_api.get("/settings/grading").json()
    assert _conn(month, "openai_compatible")["month_spent_usd"] > 0
    # the rule off: the default (Azure) grades, with the Azure key
    owner_api.put("/settings/grading/options", {"harder_model_id": None})
    owner_api.answer(ids["question_id"])
    assert azure.requests[-1].headers["api-key"] == KEY


def test_a_rejected_key_marks_only_its_connection(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    view = _add_openrouter(owner_api).json()
    mistral = _conn(view, "openai_compatible")["models"][0]["id"]
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    azure.plan = [401]
    r = owner_api.post(f"/attempts/{attempt_id}/grade-again", {"model_id": mistral})
    assert r.status_code == 503 and r.json()["details"]["reason"] == "ai_key_rejected"
    assert r.json()["details"]["connection_id"] == _conn(view, "openai_compatible")["id"]
    after = owner_api.get("/settings/grading").json()
    assert _conn(after, "openai_compatible")["state"] == "not_working"
    assert _conn(after, "openai_compatible")["reason"].startswith("The provider did not accept your key")
    assert _conn(after, "azure_openai")["state"] == "working" and after["state"] == "working"
    assert after["not_working"] == 1
    # nothing was sent anywhere else; the answer waits, and the default still grades it
    assert _attempt(attempt_id).status == "saved_awaiting_evaluation"
    r = owner_api.post("/grading/grade", {"attempt_ids": [attempt_id]})
    assert r.status_code == 202
    assert _attempt(attempt_id).status == "evaluated" and azure.requests[-1].headers["api-key"] == KEY


def test_a_batch_stops_only_the_connection_that_failed(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="when_asked")
    view = _add_openrouter(owner_api).json()
    mistral = _conn(view, "openai_compatible")["models"][0]["id"]
    owner_api.put("/settings/grading/options", {"harder_model_id": mistral})  # all Bloom 4 answers go to OpenRouter
    ids = owner_api.course_with_question()
    first = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    second = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    sent = len(azure.requests)
    azure.plan = [401]  # OpenRouter refuses the key
    assert owner_api.post("/grading/grade", {"attempt_ids": [first, second]}).status_code == 202
    assert len(azure.requests) == sent + 1  # the second was not sent to the same connection
    assert _attempt(first).last_evaluation_error == "ai_key_rejected"
    assert _attempt(second).last_evaluation_error == "ai_key_rejected"
    assert _attempt(second).status == "saved_awaiting_evaluation"


def test_changing_a_connection_tests_it_at_its_own_address(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api)
    view = _add_openrouter(owner_api).json()
    cid = _conn(view, "openai_compatible")["id"]
    # a saved key never goes to a new address
    r = owner_api.put(
        f"/settings/grading/connections/{cid}",
        {"provider": "openai_compatible", "base_url": "https://api.example.com/v1", "model": OR_MODEL},
    )
    assert r.status_code == 422 and r.json()["code"] == "grading_key_missing"
    # a new key at the same address, and another model there
    r = owner_api.put(
        f"/settings/grading/connections/{cid}",
        {
            "provider": "openai_compatible",
            "base_url": OR_URL,
            "model": "mistralai/mistral-large",
            "api_key": "sk-or-NEW-SECRET-9zz9",
            "price_in_per_mtok": 2,
            "price_out_per_mtok": 6,
        },
    )
    assert r.status_code == 200, r.text
    other = _conn(r.json(), "openai_compatible")
    assert other["key_hint"] == "9zz9" and len(other["models"]) == 2
    assert r.json()["model"] == "recallspring-grading"  # the default stays at Azure
    assert keys.load(_user_id(owner_api)) == KEY  # the rollback file keeps the default's key
    # the same address as another connection is refused
    r = owner_api.put(
        f"/settings/grading/connections/{cid}",
        {"provider": "azure_openai", "base_url": "https://my-res.openai.azure.com", "model": "x", "api_key": "k"},
    )
    assert r.status_code == 409 and r.json()["code"] == "grading_connection_exists"


def test_another_learners_connection_is_not_found_even_before_their_own_setup(owner_api: Api, azure: FakeAzure) -> None:
    """Found by the isolation sweep (2026-12-08): a learner without grading who named someone else's connection got a
    first setup of their own instead of 404."""
    _set_up(owner_api)
    cid = _add_openrouter(owner_api).json()["connections"][1]["id"]
    make_user("intruder")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        assert other.login("intruder").status_code == 200
        sent = len(azure.requests)
        body = {
            "provider": "openai_compatible",
            "base_url": OR_URL,
            "model": OR_MODEL,
            "api_key": "k",
            "monthly_limit_usd": 5,
            "price_in_per_mtok": 0.1,
            "price_out_per_mtok": 0.3,
        }
        r = other.put(f"/settings/grading/connections/{cid}", body)
        assert r.status_code == 404 and r.json()["code"] == "grading_connection_not_found"
        assert len(azure.requests) == sent  # nothing was sent anywhere
        assert other.get("/settings/grading").json().get("connections", []) == []


def test_a_default_from_another_connection_moves_the_rollback_mirror(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api)
    view = _add_openrouter(owner_api).json()
    mistral = _conn(view, "openai_compatible")["models"][0]["id"]
    r = owner_api.patch(f"/settings/grading/models/{mistral}", {"make_default": True})
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["default_model_id"] == mistral and _conn(after, "openai_compatible")["is_default"]
    assert after["provider"] == "openai_compatible" and after["base_url"] == OR_URL and after["key_hint"] == "x7Pa"
    user = _user_id(owner_api)
    assert keys.load(user) == OR_KEY  # what the previous version would read
    # the Azure connection keeps its own key
    azure_id = uuid.UUID(_conn(after, "azure_openai")["id"])
    assert keys.load(user, azure_id) == KEY
    with new_session() as db:
        row = db.scalar(select(AiGradingSettings))
        assert row is not None and (row.model, row.provider) == (OR_MODEL, "openai_compatible")


def test_removing_a_connection_keeps_the_grades_and_turns_off_its_rule(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api, mode="right_away")
    view = _add_openrouter(owner_api).json()
    other = _conn(view, "openai_compatible")
    mistral = other["models"][0]["id"]
    owner_api.put("/settings/grading/options", {"harder_model_id": mistral})
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert _attempt(attempt_id).status == "evaluated"
    # the default's connection cannot go while another exists
    azure_id = _conn(view, "azure_openai")["id"]
    r = owner_api.post(f"/settings/grading/connections/{azure_id}/remove")
    assert r.status_code == 409 and r.json()["code"] == "grading_connection_has_default"
    # the other one can: its key file, its models and the rule for harder questions go; grades and the ledger stay
    r = owner_api.post(f"/settings/grading/connections/{other['id']}/remove")
    assert r.status_code == 200, r.text
    after = r.json()
    assert [c["provider"] for c in after["connections"]] == ["azure_openai"] and after["harder_model_id"] is None
    assert after["earlier_spent_usd"] > 0  # its spending still counts this month
    assert len(_key_files()) == 2 and keys.load(_user_id(owner_api), uuid.UUID(other["id"])) is None
    with new_session() as db:
        assert db.get(AiGradingConnection, uuid.UUID(other["id"])) is None
        assert db.get(AiGradingModel, uuid.UUID(mistral)) is None
        evaluation = db.scalar(select(AiUsageLedger).where(AiUsageLedger.task == "evaluation"))
        assert evaluation is not None and evaluation.connection_id is None
        actions = [a.action for a in db.scalars(select(AuditEvent).where(AuditEvent.action.like("ai.grading%")))]
        assert "ai.grading_connection_removed" in actions
    assert _attempt(attempt_id).status == "evaluated"
    # the last connection is Remove all keys
    r = owner_api.post(f"/settings/grading/connections/{azure_id}/remove")
    assert r.status_code == 200 and r.json()["configured"] is False
    assert _key_files() == []


def test_a_key_from_before_several_connections_is_still_found(owner_api: Api, azure: FakeAzure) -> None:
    """After migration 0049 only ``grading-<user>.age`` exists: the default connection reads it and keeps a copy."""
    view = _set_up(owner_api, mode="when_asked").json()
    user = _user_id(owner_api)
    cid = uuid.UUID(view["connections"][0]["id"])
    keys.delete(user, cid)
    assert keys.load(user, cid) is None and keys.load(user) == KEY
    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    assert owner_api.post("/grading/grade", {"attempt_ids": [attempt_id]}).status_code == 202
    assert _attempt(attempt_id).status == "evaluated" and azure.requests[-1].headers["api-key"] == KEY
    assert keys.load(user, cid) == KEY
