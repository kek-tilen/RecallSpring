"""Database connections cover the worker threads (2026-12-01).

Routes run in AnyIO's worker threads (40 by default). With fewer connections than threads, a burst of parallel
requests (an assistant reading many sections at once) left some requests holding a connection while waiting for a
thread and the others waiting for a connection, until the 30 s pool timeout ("QueuePool limit ... reached")."""

from __future__ import annotations

import anyio.to_thread
import pytest

from recallspring_api.config import get_settings
from recallspring_api.db import get_engine


@pytest.mark.anyio
async def test_the_pool_has_a_connection_for_every_worker_thread() -> None:
    threads = anyio.to_thread.current_default_thread_limiter().total_tokens
    pool = get_engine().pool
    assert pool.size() + pool._max_overflow >= threads  # type: ignore[attr-defined]
    settings = get_settings()
    assert (settings.db_pool_size, settings.db_max_overflow) == (10, 30)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
