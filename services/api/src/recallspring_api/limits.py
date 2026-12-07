"""Per-learner limits in the API process (ADR-016 §7, 2026-12-07).

* Requests: each learner may make ``learner_requests_per_minute`` requests a minute (300 by default, web and
  assistants together; 0 turns it off). Over it the API answers 429 ``too_many_requests`` with ``Retry-After``;
  the web app fetches reads again by itself, writes show the message and keep what was typed.
* Drawing: pages and assistants' page images are drawn by separate processes, two at once on the server and one at
  a time for each learner. A request waits for its turn on the event loop, holding no server thread meanwhile, and
  gives up after ``DRAW_WAIT_SECONDS`` with 503 ``drawing_busy``.

In-process, like the sign-in limiter: the API runs as one process (ADR-001); several processes would each count
their own share. Only counts are kept, never what was requested.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date

from . import clock
from .config import get_settings
from .errors import ApiError

WINDOW_SECONDS = 60.0
DRAW_TOTAL = 2
DRAW_WAIT_SECONDS = 60.0


class RequestLimiter:
    """Sliding one-minute window per key."""

    def __init__(self, per_minute: int, now: Callable[[], float] = time.monotonic) -> None:
        self.per_minute = per_minute
        self.now = now
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._swept = 0.0

    def hit(self, key: str) -> int | None:
        """Count one request. Returns None when allowed, else the whole seconds to wait (at least 1)."""
        with self._lock:
            now = self.now()
            if now - self._swept > WINDOW_SECONDS:  # forget learners without recent requests
                self._swept = now
                for k in [k for k, q in self._hits.items() if not q or now - q[-1] > WINDOW_SECONDS]:
                    del self._hits[k]
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= WINDOW_SECONDS:
                q.popleft()
            if len(q) >= self.per_minute:
                return max(1, int(q[0] + WINDOW_SECONDS - now + 0.999))
            q.append(now)
            return None


class _Limited:
    """How often the limit answered 429 today (for Settings › Server; numbers only)."""

    def __init__(self) -> None:
        self.day: date | None = None
        self.times = 0
        self.learners: set[uuid.UUID] = set()
        self.lock = threading.Lock()

    def record(self, user_id: uuid.UUID) -> None:
        with self.lock:
            today = clock.now().date()
            if self.day != today:
                self.day, self.times, self.learners = today, 0, set()
            self.times += 1
            self.learners.add(user_id)

    def view(self) -> dict[str, int]:
        with self.lock:
            if self.day != clock.now().date():
                return {"times": 0, "learners": 0}
            return {"times": self.times, "learners": len(self.learners)}


_limiter: RequestLimiter | None = None
_limiter_lock = threading.Lock()
limited = _Limited()


def _current() -> RequestLimiter | None:
    global _limiter
    per_minute = get_settings().learner_requests_per_minute
    if per_minute <= 0:
        return None
    with _limiter_lock:
        if _limiter is None or _limiter.per_minute != per_minute:
            _limiter = RequestLimiter(per_minute)
        return _limiter


def reset() -> None:
    """Tests: start with empty counts."""
    global _limiter
    with _limiter_lock:
        _limiter = None
    with limited.lock:
        limited.day, limited.times, limited.learners = None, 0, set()


def count_request(user_id: uuid.UUID) -> None:
    """One request of a signed-in learner (web session or connector token). Raises 429 over the limit."""
    limiter = _current()
    if limiter is None:
        return
    wait = limiter.hit(str(user_id))
    if wait is None:
        return
    limited.record(user_id)
    raise ApiError(
        429,
        "too_many_requests",
        f"Too many requests at once from your account. Wait {wait} second{'' if wait == 1 else 's'} and try again.",
        {"retry_after": wait},
        headers={"Retry-After": str(wait)},
    )


# ---------------------------------------------------------------- drawing slots


class _DrawSlots:
    """Two drawings at once in this process, one per learner. Waiting happens on the event loop (no thread)."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.loop: asyncio.AbstractEventLoop | None = None
        self.all: asyncio.Semaphore | None = None
        self.learners: dict[uuid.UUID, tuple[asyncio.Lock, int]] = {}

    def _bind(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self.loop is not loop or self.all is None:  # a new event loop (tests start one per client)
            self.loop, self.all, self.learners = loop, asyncio.Semaphore(self.total), {}
        return self.all

    @asynccontextmanager
    async def slot(self, user_id: uuid.UUID, wait: float = DRAW_WAIT_SECONDS) -> AsyncIterator[None]:
        everyone = self._bind()
        lock, users = self.learners.get(user_id) or (asyncio.Lock(), 0)
        self.learners[user_id] = (lock, users + 1)
        try:
            try:
                async with asyncio.timeout(wait):
                    await lock.acquire()
                    try:
                        await everyone.acquire()
                    except BaseException:
                        lock.release()
                        raise
            except TimeoutError as exc:
                raise ApiError(
                    503,
                    "drawing_busy",
                    "Many pages are being drawn right now. Try again in a moment.",
                    headers={"Retry-After": "5"},
                ) from exc
            try:
                yield
            finally:
                everyone.release()
                lock.release()
        finally:
            lock_now, left = self.learners.get(user_id, (lock, 1))
            if left <= 1:
                self.learners.pop(user_id, None)
            else:
                self.learners[user_id] = (lock_now, left - 1)


drawing = _DrawSlots(DRAW_TOTAL)
