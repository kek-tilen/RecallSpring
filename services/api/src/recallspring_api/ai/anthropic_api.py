"""Grading with the learner's own Claude key, through Anthropic's official SDK (2026-11-29).

Two presets of one adapter (docs/04 → Grading in the app):

* ``anthropic_api``: the Claude API at ``https://api.anthropic.com``; ``model`` is a Claude model id.
* ``foundry_anthropic``: Claude in Microsoft Foundry, ``https://<resource>.services.ai.azure.com/anthropic``;
  ``model`` is the learner's deployment name (by default the model id). Keys only, no Microsoft Entra sign-in.

Only RecallSpring's grading request is sent: the instructions, the question, the learner's answer and the cited
excerpts, with a JSON schema for the reply (``output_config.format``). The key is passed to the client explicitly,
so the SDK never reads credentials or a base URL from the server's environment. The SDK's own retries are off
(grading retries busy providers itself), and errors keep a short code only, never the provider's message.

A refusal is not sent to another model: the answer waits with ``ai_declined``. Nothing here switches provider.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import anthropic
import httpx2

from .provider import (
    ConnectionStatus,
    ModelInfo,
    ProviderBusy,
    ProviderCapabilities,
    ProviderDeclined,
    ProviderError,
    ProviderInvalidOutput,
    ProviderKeyRejected,
    ProviderModelNotFound,
    ProviderQuotaExhausted,
    ProviderTimeout,
    ProviderUnavailable,
    ProviderUnsupported,
    SourceExcerpt,
    StructuredRequest,
    StructuredResult,
    TurnEvent,
    Usage,
)

PROVIDERS = ("anthropic_api", "foundry_anthropic")
LABELS = {"anthropic_api": "Claude (Anthropic)", "foundry_anthropic": "Claude in Microsoft Foundry"}
ANTHROPIC_URL = "https://api.anthropic.com"
FOUNDRY_HOST_SUFFIX = ".services.ai.azure.com"

# How much the model thinks before it answers (output_config.effort). Thinking is paid as output; grading asks for
# little by default, and the learner can choose more for one model (Settings › Edit).
EFFORTS = ("low", "medium", "high")
DEFAULT_EFFORT = "low"

# Tests replace this with an httpx2.MockTransport; None means the real network.
TRANSPORT: httpx2.AsyncBaseTransport | None = None


class UrlRefused(ValueError):
    """The address cannot be used for grading (shown to the learner as the reason)."""


def normalize_url(provider: str, raw: str | None) -> str:
    """The base URL to store. The Claude API has one address; Foundry takes the Target URI (or just the resource's
    address) and keeps ``https://<resource>.services.ai.azure.com/anthropic``."""
    if provider == "anthropic_api":
        return ANTHROPIC_URL
    url = (raw or "").strip()
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host.endswith(FOUNDRY_HOST_SUFFIX) or host == FOUNDRY_HOST_SUFFIX[1:]:
        raise UrlRefused("A Claude in Foundry endpoint looks like https://<resource>.services.ai.azure.com/anthropic.")
    if parts.username or parts.password or parts.query or parts.fragment or parts.port not in (None, 443):
        raise UrlRefused("Enter the address without a user name, port, query or #.")
    return f"https://{host}/anthropic"


class AnthropicProvider:
    def __init__(
        self,
        provider: str,
        base_url: str,
        model: str,
        api_key: str,
        *,
        timeout: float,
        max_output: int,
        effort: str | None = None,
    ):
        if provider not in PROVIDERS:
            raise ValueError(provider)
        self.id = provider
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._key = api_key
        self.timeout = timeout
        self.max_output = max_output
        self.effort = effort if effort in EFFORTS else DEFAULT_EFFORT

    def __repr__(self) -> str:  # never the key
        return f"AnthropicProvider({self.id!r}, {self.base_url!r}, {self.model!r})"

    def capabilities(self, model: str) -> ProviderCapabilities:
        return ProviderCapabilities(structured_output=True, usage_reporting=True)

    async def connection_status(self) -> ConnectionStatus:
        return ConnectionStatus("connected" if self._key else "not_configured")

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(self.model, self.model)]

    def stream_turn(
        self, model: str, instructions: str, history: list[dict[str, str]], sources: tuple[SourceExcerpt, ...]
    ) -> AsyncIterator[TurnEvent]:
        raise ProviderUnsupported("grading only")

    def _client(self, http: httpx2.AsyncClient) -> anthropic.AsyncAnthropic:
        if self.id == "foundry_anthropic":
            return anthropic.AsyncAnthropicFoundry(
                api_key=self._key, base_url=f"{self.base_url}/", max_retries=0, timeout=self.timeout, http_client=http
            )
        return anthropic.AsyncAnthropic(
            api_key=self._key, base_url=self.base_url, max_retries=0, timeout=self.timeout, http_client=http
        )

    def params(self, request: StructuredRequest, effort: str | None) -> dict[str, Any]:
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": request.json_schema}}
        if effort:
            output_config["effort"] = effort
        return {
            "model": self.model,
            "max_tokens": self.max_output,
            "system": request.instructions,
            "messages": [{"role": "user", "content": request.input_text}],
            "output_config": output_config,
        }

    async def generate_structured(self, request: StructuredRequest) -> StructuredResult:
        async with httpx2.AsyncClient(transport=TRANSPORT, timeout=self.timeout, follow_redirects=False) as http:
            client = self._client(http)
            try:
                message = await client.messages.create(**self.params(request, self.effort))
            except anthropic.BadRequestError as exc:
                # An older model that takes no effort setting: once more without it (a refused request costs nothing).
                if "effort" not in (exc.message or "").lower():
                    raise _mapped(exc) from exc
                try:
                    message = await client.messages.create(**self.params(request, None))
                except anthropic.APIError as again:
                    raise _mapped(again) from again
            except anthropic.APIError as exc:
                raise _mapped(exc) from exc
        return _result(self.id, self.model, message)


def _result(provider: str, fallback_model: str, message: Any) -> StructuredResult:
    usage = _usage(message.usage)
    model = str(getattr(message, "model", "") or fallback_model)[:120]
    stop = getattr(message, "stop_reason", None)
    if stop == "refusal":
        raise _with_usage(ProviderDeclined("refusal"), usage, model)
    if stop in ("max_tokens", "model_context_window_exceeded"):
        raise _with_usage(ProviderInvalidOutput("reply cut off at the length limit"), usage, model)
    text = "".join(block.text for block in message.content if getattr(block, "type", None) == "text")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise _with_usage(ProviderInvalidOutput("reply is not JSON"), usage, model) from exc
    return StructuredResult(data=data, provider=provider, model=model, simulated=False, usage=usage)


def _usage(raw: Any) -> Usage | None:
    if raw is None:
        return None
    cached = int(getattr(raw, "cache_read_input_tokens", None) or 0)
    written = int(getattr(raw, "cache_creation_input_tokens", None) or 0)
    return Usage(
        # Cached input is counted at the full price here (RecallSpring does not cache; a hit is rare and small).
        input_tokens=int(raw.input_tokens or 0) + cached + written,
        output_tokens=int(raw.output_tokens or 0),
        cache_read_input_tokens=cached,
        cache_creation_input_tokens=written,
    )


def _with_usage(exc: ProviderError, usage: Usage | None, model: str) -> ProviderError:
    """A reply that came back was billed even when it cannot be used: keep its usage and model for the ledger."""
    exc.usage = usage  # type: ignore[attr-defined]
    exc.model = model  # type: ignore[attr-defined]
    return exc


def _mapped(exc: anthropic.APIError) -> ProviderError:
    """The SDK's typed error as RecallSpring's reason; only a short code is kept."""
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderTimeout("timeout")
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderUnavailable("unreachable")
    if not isinstance(exc, anthropic.APIStatusError):
        return ProviderError("provider_error")
    status = exc.status_code
    kind = _error_type(exc)
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return ProviderKeyRejected(kind or str(status))
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderModelNotFound(kind or "404")
    if isinstance(exc, anthropic.PaymentRequiredError):
        return ProviderQuotaExhausted(kind or "402")
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderBusy(kind or "429")
    if isinstance(exc, anthropic.BadRequestError):
        if "credit balance" in (exc.message or "").lower():
            return ProviderQuotaExhausted("credit_balance")
        return ProviderUnsupported(kind or "400")
    if isinstance(exc, anthropic.UnprocessableEntityError):
        return ProviderUnsupported(kind or "422")
    if status in (503, 529) or isinstance(exc, anthropic.OverloadedError):
        return ProviderBusy(kind or str(status))
    if status >= 500:
        return ProviderUnavailable(kind or str(status))
    return ProviderError(kind or str(status))


def _error_type(exc: anthropic.APIStatusError) -> str:
    body = exc.body if isinstance(exc.body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    return str(error.get("type") or "")[:60]
