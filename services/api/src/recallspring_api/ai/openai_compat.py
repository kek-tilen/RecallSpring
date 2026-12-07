"""Grading with the learner's own key through an OpenAI-compatible Chat Completions API (2026-11-29).

Two presets of one adapter (docs/04 → Grading in the app):

* ``azure_openai``: Azure OpenAI's v1 API, ``https://<resource>.openai.azure.com/openai/v1/chat/completions``; the
  ``model`` field is the learner's deployment name and the key goes in the ``api-key`` header.
* ``openai``: OpenAI itself at its one address, ``https://api.openai.com/v1`` (ADR-016 §8, 2026-12-07: offered on
  Cloud, where a free address is not).
* ``openai_compatible``: any service with the same API (Gemini's compatible endpoint, OpenRouter, a local model
  server); ``<base URL>/chat/completions`` with a Bearer key. A server of one's own only.

Only RecallSpring's grading request is sent: instructions, the question, the learner's answer and the cited
excerpts, with a strict JSON schema for the reply. The key is never logged; errors keep a short code only, never the
provider's message (it can quote the request).
"""

from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import socket
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

from .provider import (
    ConnectionStatus,
    ModelInfo,
    ProviderBusy,
    ProviderCapabilities,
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

PROVIDERS = ("azure_openai", "openai", "openai_compatible")
LABELS = {"azure_openai": "Azure OpenAI", "openai": "OpenAI", "openai_compatible": "OpenAI-compatible"}
OPENAI_URL = "https://api.openai.com/v1"
OPENAI_HOST = "api.openai.com"
AZURE_HOST_SUFFIXES = (".openai.azure.com", ".services.ai.azure.com", ".cognitiveservices.azure.com")
# JSON Schema keywords that strict structured output does not accept; RecallSpring checks them itself afterwards.
_UNSUPPORTED_KEYWORDS = (
    "maxLength",
    "minLength",
    "maxItems",
    "minItems",
    "maxProperties",
    "format",
    "minimum",
    "maximum",
)
_DROPPED = ("allOf", "$schema", "$id", "title")

# A grading reply is a few KB; anything above this is refused before it fills the API's memory (2026-12-06).
MAX_REPLY_BYTES = 1024**2

# Tests replace this with an httpx.MockTransport; None means the real network.
TRANSPORT: httpx.AsyncBaseTransport | None = None


class UrlRefused(ValueError):
    """The address cannot be used for grading (shown to the learner as the reason)."""


def normalize_url(provider: str, raw: str, allow_private: bool = False) -> str:
    """The base URL to store: Azure ``https://<resource>.<azure host>/openai/v1``; others as given, without a slash
    at the end. Plain http and private addresses only when the server allows them (a model on the same network).
    OpenAI has one address, whatever was typed."""
    if provider == "openai":
        return OPENAI_URL
    url = (raw or "").strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise UrlRefused("Enter the full address, starting with https://.")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise UrlRefused("Enter the address without a user name, query or #.")
    host = parts.hostname.lower()
    if provider == "azure_openai":
        if parts.scheme != "https" or not host.endswith(AZURE_HOST_SUFFIXES):
            raise UrlRefused("An Azure OpenAI endpoint looks like https://<resource>.openai.azure.com.")
        return f"https://{host}/openai/v1"
    if allow_private:
        return url
    if parts.scheme != "https" or host.endswith(".") or not public_host(host):
        raise UrlRefused(PRIVATE)
    return url


PRIVATE = (
    "Use an https:// address on the internet. A model on your own network needs the server setting "
    "RS_GRADING_ALLOW_PRIVATE_URLS=true."
)


def _resolve(host: str) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


# Tests replace this; the real one asks the system's resolver.
RESOLVE: Callable[[str], list[str]] = _resolve


def _global(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def public_host(host: str) -> bool:
    """Whether every address the name stands for is on the internet (2026-12-06). A name is resolved, not only
    checked as an IP literal: ``localhost.``, a Docker service name, an intranet name, ``127.1`` or ``2130706433``
    all reach this server's own network. A name that does not resolve is not public."""
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return _global(host)
    except ValueError:
        pass
    try:
        addresses = RESOLVE(host)
    except (OSError, UnicodeError):
        return False
    try:
        return bool(addresses) and all(_global(a) for a in addresses)
    except ValueError:
        return False


def strict_schema(schema: dict[str, Any], drop: tuple[str, ...] = ()) -> dict[str, Any]:
    """A copy every OpenAI-compatible strict mode accepts: every property required (optional ones may be null),
    no conditionals and none of the length or range keywords. The reply is still validated against the full
    schema by RecallSpring."""

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            out = {k: clean(v) for k, v in node.items() if k not in _UNSUPPORTED_KEYWORDS and k not in _DROPPED}
            if "enum" in out and "type" not in out and all(isinstance(v, str) for v in out["enum"]):
                out["type"] = "string"
            if out.get("type") == "object" and "properties" in out:
                out["required"] = list(out["properties"])
                out["additionalProperties"] = False
            return out
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    copied = copy.deepcopy(schema)
    for key in drop:
        copied.get("properties", {}).pop(key, None)
    return clean(copied)


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
        err = body.get("error") if isinstance(body, dict) else None
        code = (err or {}).get("code") or (err or {}).get("type") or ""
        return str(code)[:60]
    except (ValueError, AttributeError):
        return ""


class OpenAICompatibleProvider:
    def __init__(
        self,
        provider: str,
        base_url: str,
        model: str,
        api_key: str,
        *,
        timeout: float,
        max_output: int,
        allow_private: bool = False,
    ):
        if provider not in PROVIDERS:
            raise ValueError(provider)
        self.id = provider
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._key = api_key
        self.timeout = timeout
        self.max_output = max_output
        self.allow_private = allow_private

    def __repr__(self) -> str:  # never the key
        return f"OpenAICompatibleProvider({self.id!r}, {self.base_url!r}, {self.model!r})"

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

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.id == "azure_openai":
            headers["api-key"] = self._key
        elif self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        return headers

    def _body(self, request: StructuredRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.instructions},
                {"role": "user", "content": request.input_text},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": request.schema_name, "strict": True, "schema": request.json_schema},
            },
        }
        # Reasoning models at Azure and OpenAI take max_completion_tokens (not max_tokens); others take max_tokens.
        host = (urlsplit(self.base_url).hostname or "").lower()
        if self.id in ("azure_openai", "openai") or host == OPENAI_HOST:
            body["max_completion_tokens"] = self.max_output
        else:
            body["max_tokens"] = self.max_output
        return body

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        """POST and read the reply in pieces: more than ``MAX_REPLY_BYTES`` is refused, and the whole call (not only
        each read) ends after ``timeout`` seconds (2026-12-06). The address is the learner's, so its reply is
        untrusted."""

        async def call() -> httpx.Response:
            async with (
                httpx.AsyncClient(transport=TRANSPORT, timeout=self.timeout, follow_redirects=False) as client,
                client.stream(
                    "POST", f"{self.base_url}/chat/completions", headers=self._headers(), json=body
                ) as streamed,
            ):
                content = bytearray()
                async for chunk in streamed.aiter_bytes():  # decoded: a compressed reply counts unpacked
                    content += chunk
                    if len(content) > MAX_REPLY_BYTES:
                        raise ProviderInvalidOutput("reply too large")
                return httpx.Response(streamed.status_code, content=bytes(content))

        host = urlsplit(self.base_url).hostname or ""
        if not self.allow_private and self.id == "openai_compatible" and not await asyncio.to_thread(public_host, host):
            raise ProviderUnavailable("private_address")  # checked again on every call: names can change
        try:
            return await asyncio.wait_for(call(), self.timeout)
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise ProviderTimeout("timeout") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable("unreachable") from exc

    async def generate_structured(self, request: StructuredRequest) -> StructuredResult:
        response = await self._post(self._body(request))
        self._raise_for(response)
        try:
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderInvalidOutput("unexpected reply shape") from exc
        usage = _usage(body.get("usage"))
        if message.get("refusal"):
            raise _with_usage(ProviderInvalidOutput("refused"), usage, body)
        if choice.get("finish_reason") == "length":
            raise _with_usage(ProviderInvalidOutput("reply cut off at the length limit"), usage, body)
        try:
            data = json.loads(message.get("content") or "")
        except ValueError as exc:
            raise _with_usage(ProviderInvalidOutput("reply is not JSON"), usage, body) from exc
        return StructuredResult(
            data=data,
            provider=self.id,
            model=str(body.get("model") or self.model)[:120],
            simulated=False,
            usage=usage,
        )

    def _raise_for(self, response: httpx.Response) -> None:
        status = response.status_code
        if status < 400:
            return
        code = _error_code(response)
        if status in (401, 403):
            raise ProviderKeyRejected(code or str(status))
        if status == 404:
            raise ProviderModelNotFound(code or "404")
        if status == 429:
            if code in ("insufficient_quota", "billing_hard_limit_reached"):
                raise ProviderQuotaExhausted(code)
            raise ProviderBusy(code or "429")
        if status in (400, 422):
            if code in ("content_filter", "content_policy_violation"):
                raise ProviderInvalidOutput(code)
            raise ProviderUnsupported(code or str(status))
        if status in (500, 502, 503, 504, 529):
            if status in (503, 529):
                raise ProviderBusy(code or str(status))
            raise ProviderUnavailable(code or str(status))
        raise ProviderError(code or str(status))


def _usage(raw: Any) -> Usage | None:
    if not isinstance(raw, dict):
        return None
    cached = (raw.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return Usage(
        input_tokens=int(raw.get("prompt_tokens") or 0),
        output_tokens=int(raw.get("completion_tokens") or 0),
        cache_read_input_tokens=int(cached),
    )


def _with_usage(exc: ProviderError, usage: Usage | None, body: dict[str, Any]) -> ProviderError:
    """A failed reply can still have been billed: keep its usage and model for the ledger."""
    exc.usage = usage  # type: ignore[attr-defined]
    exc.model = str(body.get("model") or "")[:120]  # type: ignore[attr-defined]
    return exc
