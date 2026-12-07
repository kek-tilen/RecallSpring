"""Parallel tool calls (2026-12-01): an assistant may read 20 sections at once; the MCP server sends at most
API_CONCURRENCY of them per token to the API at the same time, and at most API_TOTAL in all (ADR-016 §7,
2026-12-07), so one learner's burst never slows another's or takes every database connection."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from recallspring_mcp import client as client_module
from recallspring_mcp.client import ConnectorError, RecallSpringClient

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _counting() -> tuple[httpx.MockTransport, dict[str, int]]:
    running: dict[str, int] = {}
    most: dict[str, int] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["authorization"][7:]
        for key in (token, "all"):
            running[key] = running.get(key, 0) + 1
            most[key] = max(most.get(key, 0), running[key])
        await asyncio.sleep(0.01)
        for key in (token, "all"):
            running[key] -= 1
        return httpx.Response(200, json={"path": request.url.path})

    return httpx.MockTransport(handler), most


async def test_each_token_sends_a_few_calls_at_a_time() -> None:
    transport, most = _counting()
    a = RecallSpringClient("http://api", "token-a", transport=transport)
    b = RecallSpringClient("http://api", "token-b", transport=transport)
    calls = [(a if i % 2 else b).get(f"/sections/{i}") for i in range(40)]
    results = await asyncio.gather(*calls)
    await a.aclose()
    await b.aclose()

    assert len(results) == 40 and all("/sections/" in r["path"] for r in results)
    assert most["token-a"] == most["token-b"] == client_module.API_CONCURRENCY == 4
    assert most["all"] == 8  # the two tokens no longer share four slots


async def test_the_process_sends_at_most_api_total(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "API_TOTAL", 6)
    monkeypatch.setattr(client_module, "_total", {})
    transport, most = _counting()
    clients = [RecallSpringClient("http://api", f"token-{n}", transport=transport) for n in range(4)]
    await asyncio.gather(*[clients[i % 4].get(f"/sections/{i}") for i in range(40)])
    for c in clients:
        await c.aclose()
    assert most["all"] == 6 and max(most[f"token-{n}"] for n in range(4)) <= 4


async def test_too_many_requests_tells_the_assistant_to_wait() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        body = {"code": "too_many_requests", "message": "Too many.", "details": {"retry_after": 12}}
        return httpx.Response(429, json=body, headers={"Retry-After": "12"})

    c = RecallSpringClient("http://api", "token-a", transport=httpx.MockTransport(handler))
    with pytest.raises(ConnectorError) as exc:
        await c.get("/courses")
    await c.aclose()
    text = str(exc.value)
    assert "Nothing was lost" in text and "Wait about 12 seconds" in text
