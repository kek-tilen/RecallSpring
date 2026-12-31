"""AI in Cloud (ADR-016 §8, 2026-12-07): OpenAI is its own grading provider at its one address; a Cloud server
offers Claude, Claude in Foundry, Azure OpenAI and OpenAI, never a free address; a saved connection the server does
not offer is kept but never used (and nothing switches to another key); Sign in with ChatGPT is not offered on Cloud;
the join page says up front that RecallSpring works with the learner's own AI."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from recallspring_api.ai import openai_compat
from recallspring_api.config import get_settings
from recallspring_api.db import get_engine, new_session
from recallspring_api.main import create_app
from recallspring_api.models import AiGradingConnection, AiGradingSettings
from recallspring_api.services import grading

from .conftest import Api, alembic_config
from .test_grading_connections import OR_URL, _add_openrouter, _conn
from .test_grading_in_app import FakeAzure, _attempt, _set_up

OPENAI_KEY = "sk-proj-THIS-IS-SECRET-q9Zt"


def _set_up_openai(api: Api, **extra: Any) -> Any:
    return _set_up(
        api,
        provider="openai",
        base_url="https://somewhere-else.example",
        model="gpt-5-mini",
        api_key=OPENAI_KEY,
        **extra,
    )


@pytest.fixture
def azure(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[FakeAzure]:
    """One fake for every address the grading adapter calls (Azure, OpenAI, OpenRouter)."""
    fake = FakeAzure()
    monkeypatch.setattr(get_settings(), "secrets_dir", tmp_path / "secrets")
    monkeypatch.setattr(openai_compat, "TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setattr(grading, "RETRY_DELAYS", (0.0, 0.0))
    yield fake


@pytest.fixture
def cloud(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(settings, "deployment", "cloud")
    return settings


# ---------------------------------------------------------------- OpenAI as its own provider


def test_openai_has_one_address(owner_api: Api, azure: FakeAzure) -> None:
    assert (
        _set_up(owner_api, provider="openai", base_url="", model="gpt-5-mini", api_key=None).json()["code"]
        == "grading_key_missing"
    )
    r = _set_up_openai(owner_api)
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["provider"] == "openai" and view["provider_label"] == "OpenAI"
    assert view["base_url"] == "https://api.openai.com/v1"  # whatever was typed
    last = azure.requests[-1]
    assert str(last.url) == "https://api.openai.com/v1/chat/completions"
    assert last.headers["authorization"] == f"Bearer {OPENAI_KEY}" and "api-key" not in last.headers
    body = azure.bodies()[-1]
    assert "max_completion_tokens" in body and "max_tokens" not in body
    assert OPENAI_KEY not in r.text


def test_other_at_api_openai_com_is_saved_as_openai(owner_api: Api, azure: FakeAzure) -> None:
    _set_up(owner_api)
    view = _add_openrouter(owner_api, base_url="https://api.openai.com/v1/", model="gpt-5-mini").json()
    assert [c["provider"] for c in view["connections"]] == ["azure_openai", "openai"]
    again = _add_openrouter(owner_api, base_url="https://API.openai.com/v1", model="gpt-5-mini")
    assert again.json()["code"] == "grading_connection_exists"  # the same connection, not a second one


# ---------------------------------------------------------------- Cloud's list


def test_cloud_offers_four_providers_and_no_free_address(owner_api: Api, azure: FakeAzure, cloud: Any) -> None:
    cloud.grading_allow_private_urls = True  # a server setting that does not apply on Cloud
    try:
        view = owner_api.get("/settings/grading").json()
        assert view["providers"] == ["anthropic_api", "foundry_anthropic", "azure_openai", "openai"]
        assert view["cloud"] is True and view["allow_private_urls"] is False
        r = _set_up(owner_api, provider="openai_compatible", base_url=OR_URL, model="m", api_key="k")
        assert r.status_code == 422 and r.json()["code"] == "grading_provider_not_offered"
        assert r.json()["message"] == "Not offered on this server: remove it or choose another provider."
        assert _set_up(owner_api, base_url="https://my-res.example.com").json()["code"] == "grading_url_refused"
        assert _set_up_openai(owner_api).status_code == 200
    finally:
        cloud.grading_allow_private_urls = False


def test_a_connection_the_server_does_not_offer_is_kept_but_never_used(
    owner_api: Api, azure: FakeAzure, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _set_up(owner_api, provider="openai_compatible", base_url=OR_URL, model="mistral", price_in_per_mtok=0.1,
                price_out_per_mtok=0.3, api_key="sk-or-key", mode="right_away")  # fmt: skip
    assert r.status_code == 200, r.text
    view = _set_up_openai_as_connection(owner_api)
    gpt = _conn(view, "openai")["models"][0]["id"]
    sent = len(azure.requests)

    monkeypatch.setattr(settings, "deployment", "cloud")  # the server becomes a Cloud server
    view = owner_api.get("/settings/grading").json()
    other = _conn(view, "openai_compatible")
    assert other["offered"] is False and other["reason"].startswith("Not offered on this server")
    assert _conn(view, "openai")["offered"] is True and view["default_not_offered"] is True

    ids = owner_api.course_with_question()
    attempt_id = owner_api.answer(ids["question_id"]).json()["attempt_id"]
    row = _attempt(attempt_id)
    assert row.status != "evaluated" and row.last_evaluation_error == "ai_not_offered"  # saved, waiting
    assert len(azure.requests) == sent  # nothing was sent anywhere, not to the other key either
    r = owner_api.post(f"/attempts/{attempt_id}/evaluate", {})
    assert r.status_code == 409 and r.json()["code"] == "ai_not_offered"

    added = owner_api.post("/settings/grading/models", {"connection_id": other["id"], "model": "another"})
    assert added.json()["code"] == "grading_provider_not_offered"
    # the learner chooses: an offered model becomes the default, and grading goes on with it
    assert owner_api.patch(f"/settings/grading/models/{gpt}", {"make_default": True}).status_code == 200
    assert owner_api.get("/settings/grading").json()["default_not_offered"] is False
    back = owner_api.patch(f"/settings/grading/models/{other['models'][0]['id']}", {"make_default": True})
    assert back.json()["code"] == "grading_provider_not_offered"
    assert owner_api.post(f"/attempts/{attempt_id}/evaluate", {}).status_code == 200
    assert str(azure.requests[-1].url).startswith("https://api.openai.com/")
    assert owner_api.post(f"/settings/grading/connections/{other['id']}/remove").status_code == 200  # still removable


def _set_up_openai_as_connection(api: Api) -> dict[str, Any]:
    body = {"provider": "openai", "model": "gpt-5-mini", "api_key": OPENAI_KEY}
    r = api.post("/settings/grading/connections", body)
    assert r.status_code == 200, r.text
    return dict(r.json())


# ---------------------------------------------------------------- ChatGPT and the join page


def test_sign_in_with_chatgpt_is_not_offered_on_cloud(owner_api: Api, cloud: Any) -> None:
    assert owner_api.get("/ai/chatgpt").json()["unavailable_reason"] == "not_offered"
    r = owner_api.post("/ai/chatgpt/connect")
    assert r.status_code == 409 and r.json()["code"] == "chatgpt_not_offered"
    assert "not offered on a shared server" in r.json()["message"]


def test_the_join_page_knows_it_is_a_cloud_server(
    owner_api: Api, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = owner_api.post("/server/invitations", {"note": None}).json()["code"]
    with TestClient(create_app()) as anonymous:

        def ask(c: str) -> dict[str, Any]:
            answer = anonymous.post("/api/v1/auth/invitation", json={"code": c}).json()
            return {k: answer[k] for k in ("valid", "cloud")}  # the rest is about email (test_mail.py)

        assert ask(code) == {"valid": True, "cloud": False}
        monkeypatch.setattr(settings, "deployment", "cloud")
        assert ask(code) == {"valid": True, "cloud": True}
        assert ask("not-a-code-at-all") == {"valid": False, "cloud": False}


# ---------------------------------------------------------------- migration 0070


def test_migration_0070_turns_other_at_openai_into_openai_and_back(owner_api: Api, azure: FakeAzure) -> None:
    assert _set_up_openai(owner_api).status_code == 200
    get_engine().dispose()
    cfg = alembic_config(os.environ["RS_DATABASE_URL"])
    try:
        command.downgrade(cfg, "0069")
        with get_engine().connect() as conn:
            for table in ("ai_grading_settings", "ai_grading_connections"):
                assert conn.scalar(text(f"SELECT provider FROM {table}")) == "openai_compatible"  # noqa: S608
        get_engine().dispose()
    finally:
        command.upgrade(cfg, "head")
    with new_session() as db:
        assert db.scalar(select(AiGradingSettings.provider)) == "openai"
        conn = db.scalar(select(AiGradingConnection))
        assert conn is not None and (conn.provider, conn.base_url) == ("openai", openai_compat.OPENAI_URL)
    assert owner_api.get("/settings/grading").json()["connections"][0]["has_key"]  # the same key file
    assert grading.offered("openai")
