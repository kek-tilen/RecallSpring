"""Parallel tool calls (2026-12-01): an assistant may read 20 sections at once; the MCP server sends at most
API_CONCURRENCY of them to the API at the same time, so a burst never takes every database connection."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from recallspring_mcp import client as client_module
from recallspring_mcp.client import RecallSpringClient

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_a_burst_of_calls_reaches_the_api_a_few_at_a_time() -> None:
    running = 0
    most = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return httpx.Response(200, json={"path": request.url.path})

    transport = httpx.MockTransport(handler)
    # two clients (the remote server makes one per token) share the same limit
    a = RecallSpringClient("http://api", "token-a", transport=transport)
    b = RecallSpringClient("http://api", "token-b", transport=transport)
    calls = [(a if i % 2 else b).get(f"/sections/{i}") for i in range(20)]
    results = await asyncio.gather(*calls)
    await a.aclose()
    await b.aclose()

    assert len(results) == 20 and all("/sections/" in r["path"] for r in results)
    assert most == client_module.API_CONCURRENCY == 4
