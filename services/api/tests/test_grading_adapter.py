"""Grading in the app (2026-11-29): the OpenAI-compatible adapter (Azure OpenAI preset and others), the address
rules, the strict schema, the encrypted key file and the price table. No database: these run on their own too
(``pytest --noconftest tests/test_grading_adapter.py``)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from typing import Any

import httpx
import pytest

os.environ.setdefault("RS_SECRETS_DIR", tempfile.mkdtemp(prefix="recallspring-test-secrets-"))

from recallspring_api.ai import keys, openai_compat  # noqa: E402
from recallspring_api.ai.openai_compat import OpenAICompatibleProvider, UrlRefused, normalize_url, strict_schema  # noqa: E402
from recallspring_api.ai.provider import (  # noqa: E402
    ProviderBusy,
    ProviderInvalidOutput,
    ProviderKeyRejected,
    ProviderModelNotFound,
    ProviderQuotaExhausted,
    ProviderTimeout,
    ProviderUnavailable,
    ProviderUnsupported,
)
from recallspring_api.ai.tasks import assessment_output_schema, build_evaluation_request  # noqa: E402
from recallspring_api.config import get_settings  # noqa: E402

GOOD = {
    "status": "final",
    "grade": 3,
    "feedback": "Correct.",
    "confidence": "high",
    "evidence_refs": [],
    "strengths": ["names the process"],
    "gaps": [],
    "remediation": None,
}


def _reply(content: Any = GOOD, *, model: str = "gpt-5-mini-2025-08-07", finish: str = "stop", **message: Any) -> dict:
    return {
        "model": model,
        "choices": [
            {"finish_reason": finish, "message": {"role": "assistant", "content": json.dumps(content), **message}}
        ],
        "usage": {"prompt_tokens": 1200, "completion_tokens": 300, "prompt_tokens_details": {"cached_tokens": 100}},
    }


def _request() -> Any:
    return build_evaluation_request(
        model="ignored",
        question_prompt="What is osmosis?",
        bloom_level=2,
        expected_points=["water moves across a membrane"],
        answer_text="Water moves to the side with more solute.",
        answer_mode="closed_notes",
        sources=[],
    )


def _call(provider: str, base_url: str, handler: Any, key: str = "sk-test-0000abcd") -> Any:
    openai_compat.TRANSPORT = httpx.MockTransport(handler)
    try:
        adapter = OpenAICompatibleProvider(provider, base_url, "recallspring-grading", key, timeout=5, max_output=4000)
        return asyncio.run(adapter.generate_structured(_request()))
    finally:
        openai_compat.TRANSPORT = None


def test_azure_sends_the_deployment_with_the_api_key_header_and_a_strict_schema() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_reply())

    result = _call("azure_openai", "https://my-res.openai.azure.com/openai/v1", handler)
    request = seen[0]
    body = json.loads(request.content)
    assert str(request.url) == "https://my-res.openai.azure.com/openai/v1/chat/completions"
    assert request.headers["api-key"] == "sk-test-0000abcd" and "authorization" not in request.headers
    assert body["model"] == "recallspring-grading" and body["max_completion_tokens"] == 4000
    assert body["response_format"]["json_schema"]["strict"] is True
    assert "Water moves to the side with more solute." in body["messages"][1]["content"]
    assert result.provider == "azure_openai" and result.model == "gpt-5-mini-2025-08-07" and not result.simulated
    assert result.usage.input_tokens == 1200 and result.usage.output_tokens == 300
    assert result.usage.cache_read_input_tokens == 100 and result.data == GOOD


def test_other_providers_get_a_bearer_key_and_max_tokens() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_reply())

    _call("openai_compatible", "https://openrouter.example/api/v1", handler)
    assert seen[0].headers["authorization"] == "Bearer sk-test-0000abcd" and "api-key" not in seen[0].headers
    body = json.loads(seen[0].content)
    assert body["max_tokens"] == 4000 and "max_completion_tokens" not in body
    _call("openai_compatible", "https://api.openai.com/v1", handler)
    assert json.loads(seen[1].content)["max_completion_tokens"] == 4000


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (401, {"error": {"code": "invalid_api_key"}}, ProviderKeyRejected),
        (403, {}, ProviderKeyRejected),
        (404, {"error": {"code": "DeploymentNotFound"}}, ProviderModelNotFound),
        (429, {"error": {"code": "insufficient_quota"}}, ProviderQuotaExhausted),
        (429, {"error": {"code": "rate_limit_exceeded"}}, ProviderBusy),
        (503, {}, ProviderBusy),
        (400, {"error": {"code": "unsupported_parameter"}}, ProviderUnsupported),
    ],
)
def test_errors_become_short_codes(status: int, body: dict, error: type) -> None:
    with pytest.raises(error) as caught:
        _call("azure_openai", "https://my-res.openai.azure.com/openai/v1", lambda r: httpx.Response(status, json=body))
    assert "sk-test" not in str(caught.value)


def test_a_cut_off_or_refused_reply_is_invalid_but_keeps_its_usage() -> None:
    for reply in (_reply(finish="length"), _reply(refusal="I can't help with that.")):
        with pytest.raises(ProviderInvalidOutput) as caught:
            _call(
                "azure_openai",
                "https://my-res.openai.azure.com/openai/v1",
                lambda r, b=reply: httpx.Response(200, json=b),
            )
        assert caught.value.usage.input_tokens == 1200  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("https://my-res.openai.azure.com", "https://my-res.openai.azure.com/openai/v1"),
        ("https://my-res.openai.azure.com/openai/v1/", "https://my-res.openai.azure.com/openai/v1"),
        ("  https://My-Res.services.ai.azure.com/  ", "https://my-res.services.ai.azure.com/openai/v1"),
        ("https://x.cognitiveservices.azure.com/openai", "https://x.cognitiveservices.azure.com/openai/v1"),
    ],
)
def test_azure_addresses_are_normalised(given: str, stored: str) -> None:
    assert normalize_url("azure_openai", given) == stored


@pytest.mark.parametrize(
    ("provider", "url", "allow_private"),
    [
        ("azure_openai", "https://evil.example/openai.azure.com", False),
        ("azure_openai", "http://my-res.openai.azure.com", False),
        ("openai_compatible", "http://api.example.org/v1", False),
        ("openai_compatible", "https://127.0.0.1:11434/v1", False),
        ("openai_compatible", "https://10.0.0.2/v1", False),
        ("openai_compatible", "https://localhost/v1", False),
        ("openai_compatible", "https://localhost./v1", False),
        ("openai_compatible", "https://api.example.org./v1", False),
        ("openai_compatible", "https://db:5432/v1", False),
        ("openai_compatible", "https://intranet.corp.example/v1", False),
        ("openai_compatible", "https://[::ffff:10.0.0.5]/v1", False),
        ("openai_compatible", "https://100.64.0.1/v1", False),
        ("openai_compatible", "https://user:pw@api.example.org/v1", True),
        ("openai_compatible", "ftp://api.example.org", True),
    ],
)
def test_addresses_that_are_refused(provider: str, url: str, allow_private: bool) -> None:
    with pytest.raises(UrlRefused):
        normalize_url(provider, url, allow_private)


def test_a_model_on_the_own_network_needs_the_server_setting() -> None:
    assert normalize_url("openai_compatible", "http://10.0.0.2:11434/v1/", True) == "http://10.0.0.2:11434/v1"
    assert normalize_url("openai_compatible", "https://api.openai.com/v1") == "https://api.openai.com/v1"


def test_the_strict_schema_requires_every_field_and_has_no_conditionals() -> None:
    schema = strict_schema(assessment_output_schema(), drop=("rubric_version", "rubric_scores"))
    assert set(schema["required"]) == set(schema["properties"]) and schema["additionalProperties"] is False
    assert "rubric_version" not in schema["properties"] and "rubric_scores" not in schema["properties"]
    text = json.dumps(schema)
    assert "allOf" not in text and "maxLength" not in text and "maximum" not in text
    assert schema["properties"]["status"]["type"] == "string"


def test_the_key_is_stored_encrypted_and_only_its_hint_is_shown() -> None:
    get_settings.cache_clear()
    user = uuid.uuid4()
    secret = "sk-azure-THISISSECRET-9f3a"
    keys.save(user, secret)
    raw = (get_settings().secrets_dir / f"grading-{user}.age").read_bytes()
    assert secret.encode() not in raw and raw.startswith(b"age-encryption.org/")
    assert keys.load(user) == secret and keys.hint(secret) == "9f3a"
    keys.delete(user)
    assert keys.load(user) is None


def test_list_prices_match_the_longest_model_name() -> None:
    from recallspring_api.services.grading import price_for

    assert price_for("gpt-5-mini-2025-08-07") == (0.25, 2.0)
    assert price_for("gpt-5-2025-08-07") == (1.25, 10.0)
    assert price_for("gpt-4.1-nano") == (0.10, 0.40)
    assert price_for("llama-3.3-70b") is None


def test_names_are_resolved_and_numeric_forms_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """``127.1`` and ``2130706433`` are not IP literals for ``ipaddress`` but resolvers read them as loopback."""
    monkeypatch.setattr(openai_compat, "RESOLVE", lambda host: ["127.0.0.1"])
    for url in ("https://127.1:8443/v1", "https://2130706433/v1", "https://0x7f000001/v1"):
        with pytest.raises(UrlRefused):
            normalize_url("openai_compatible", url)

    def missing(host: str) -> list[str]:
        raise OSError("not found")

    monkeypatch.setattr(openai_compat, "RESOLVE", missing)
    with pytest.raises(UrlRefused):
        normalize_url("openai_compatible", "https://no-such-name.example/v1")


def test_every_call_checks_the_address_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name that pointed to the internet when saved and to the own network now is refused before the call."""
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(str(request.url))
        return httpx.Response(200, json=_reply())

    monkeypatch.setattr(openai_compat, "RESOLVE", lambda host: ["10.0.0.7"])
    with pytest.raises(ProviderUnavailable) as refused:
        _call("openai_compatible", "https://models.example.org/v1", handler)
    assert "private_address" in str(refused.value) and called == []


def test_a_reply_too_large_is_refused_while_it_arrives() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (openai_compat.MAX_REPLY_BYTES + 1))

    with pytest.raises(ProviderInvalidOutput) as refused:
        _call("openai_compatible", "https://models.example.org/v1", handler)
    assert "too large" in str(refused.value)


def test_a_reply_that_never_ends_stops_at_the_deadline() -> None:
    import asyncio

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[no-untyped-def]
            while True:
                await asyncio.sleep(0.01)
                yield b" "

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Endless())

    provider = OpenAICompatibleProvider(
        "openai_compatible", "https://models.example.org/v1", "m", "sk-test", timeout=0.3, max_output=100
    )
    openai_compat.TRANSPORT = httpx.MockTransport(handler)
    try:
        with pytest.raises(ProviderTimeout):
            asyncio.run(provider.generate_structured(_request()))
    finally:
        openai_compat.TRANSPORT = None
