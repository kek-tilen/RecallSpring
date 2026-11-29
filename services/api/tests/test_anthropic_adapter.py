"""The Claude adapter for grading with the learner's own key (2026-11-29): the request it sends through the official
SDK, and how replies and errors become RecallSpring's reasons. No database, no network."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest

from recallspring_api.ai import anthropic_api
from recallspring_api.ai.anthropic_api import AnthropicProvider, UrlRefused, normalize_url
from recallspring_api.ai.provider import (
    ProviderBusy,
    ProviderDeclined,
    ProviderInvalidOutput,
    ProviderKeyRejected,
    ProviderModelNotFound,
    ProviderQuotaExhausted,
    ProviderUnavailable,
    ProviderUnsupported,
    StructuredRequest,
)

KEY = "sk-ant-THIS-IS-SECRET-4Lk8"
GRADE = {"status": "final", "grade": 3, "feedback": "Clear.", "confidence": "medium"}


class Fake:
    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.replies: list[httpx2.Response] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.replies:
            return self.replies.pop(0)
        return ok()

    def body(self, i: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def ok(text: str = json.dumps(GRADE), stop: str = "end_turn", **usage: int) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [{"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": text}],
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 1500, "output_tokens": 700, **usage},
        },
    )


def error(status: int, kind: str, message: str = "nope") -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    f = Fake()
    monkeypatch.setattr(anthropic_api, "TRANSPORT", httpx2.MockTransport(f))
    # The adapter must never read credentials or an address from the server's environment.
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_FOUNDRY_BASE_URL"):
        monkeypatch.setenv(name, "https://wrong.example" if "URL" in name else "wrong-key")
    return f


def request() -> StructuredRequest:
    return StructuredRequest(
        task="evaluation",
        model="claude-haiku-5-5",
        instructions="Grade the answer.",
        input_text="Q: ... A: ...",
        json_schema={"type": "object", "properties": {"grade": {"type": "integer"}}, "required": ["grade"]},
        schema_name="assessment",
    )


def claude(provider: str = "anthropic_api", effort: str | None = None) -> AnthropicProvider:
    url = normalize_url(provider, "https://my-foundry.services.ai.azure.com/anthropic/v1/messages")
    return AnthropicProvider(provider, url, "claude-haiku-5-5", KEY, timeout=30, max_output=8000, effort=effort)


def run(p: AnthropicProvider) -> Any:
    return asyncio.run(p.generate_structured(request()))


def test_the_claude_api_request_has_the_schema_little_thinking_and_the_key_in_its_header(fake: Fake) -> None:
    result = run(claude())
    assert result.data == GRADE and result.model == "claude-haiku-5-5" and result.provider == "anthropic_api"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (1500, 700)
    sent = fake.requests[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {KEY}"  # how SDK 2.x sends an API key
    body = fake.body()
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 8000
    assert body["system"] == "Grade the answer." and body["messages"] == [{"role": "user", "content": "Q: ... A: ..."}]
    assert body["output_config"] == {
        "format": {"type": "json_schema", "schema": request().json_schema},
        "effort": "low",
    }
    assert "fallbacks" not in body and "thinking" not in body
    assert KEY not in repr(claude())


def test_foundry_uses_the_resource_address_and_the_chosen_effort(fake: Fake) -> None:
    run(claude("foundry_anthropic", effort="high"))
    sent = fake.requests[0]
    assert str(sent.url) == "https://my-foundry.services.ai.azure.com/anthropic/v1/messages"
    assert sent.headers["api-key"] == KEY
    assert fake.body()["output_config"]["effort"] == "high"


def test_foundry_addresses_are_checked() -> None:
    assert normalize_url("foundry_anthropic", "https://My-Foundry.services.ai.azure.com") == (
        "https://my-foundry.services.ai.azure.com/anthropic"
    )
    assert normalize_url("anthropic_api", "https://anything.example") == "https://api.anthropic.com"
    for bad in (
        "http://my-foundry.services.ai.azure.com/anthropic",
        "https://my-foundry.openai.azure.com/anthropic",
        "https://evil.example/my-foundry.services.ai.azure.com",
        "https://services.ai.azure.com/anthropic",
        "https://user@my-foundry.services.ai.azure.com/anthropic",
        "",
    ):
        with pytest.raises(UrlRefused):
            normalize_url("foundry_anthropic", bad)


def test_a_refusal_waits_as_declined_and_keeps_its_usage(fake: Fake) -> None:
    fake.replies = [ok(text="", stop="refusal")]
    with pytest.raises(ProviderDeclined) as caught:
        run(claude())
    assert caught.value.code == "ai_declined"
    assert caught.value.usage.output_tokens == 700  # type: ignore[attr-defined]
    assert len(fake.requests) == 1  # never sent to another model


def test_a_reply_cut_off_or_not_json_is_unreadable_but_billed(fake: Fake) -> None:
    fake.replies = [ok(stop="max_tokens"), ok(text="Sorry, no JSON.")]
    for _ in range(2):
        with pytest.raises(ProviderInvalidOutput) as caught:
            run(claude())
        assert caught.value.usage.input_tokens == 1500  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (error(401, "authentication_error"), ProviderKeyRejected),
        (error(403, "permission_error"), ProviderKeyRejected),
        (error(404, "not_found_error"), ProviderModelNotFound),
        (error(429, "rate_limit_error"), ProviderBusy),
        (error(529, "overloaded_error"), ProviderBusy),
        (error(500, "api_error"), ProviderUnavailable),
        (
            error(400, "invalid_request_error", "Your credit balance is too low to access the API."),
            ProviderQuotaExhausted,
        ),
        (error(400, "invalid_request_error", "output_config.format: schema not supported"), ProviderUnsupported),
    ],
)
def test_errors_become_reasons_without_the_providers_message(
    fake: Fake, reply: httpx2.Response, expected: type
) -> None:
    fake.replies = [reply]
    with pytest.raises(expected) as caught:
        run(claude())
    assert "too low" not in str(caught.value) and "not supported" not in str(caught.value)
    assert len(fake.requests) == 1  # the SDK's own retries are off


def test_a_model_without_effort_is_asked_once_more_without_it(fake: Fake) -> None:
    fake.replies = [error(400, "invalid_request_error", "effort is not supported for this model"), ok()]
    assert run(claude()).data == GRADE
    assert fake.body(0)["output_config"]["effort"] == "low" and "effort" not in fake.body(1)["output_config"]


def test_cached_input_counts_as_input(fake: Fake) -> None:
    fake.replies = [ok(cache_read_input_tokens=200)]
    usage = run(claude()).usage
    assert (usage.input_tokens, usage.cache_read_input_tokens) == (1700, 200)
