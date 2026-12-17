"""Local owner authentication: Argon2id passwords, opaque session cookies and CSRF double-submit tokens."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import AuthSession, User

SESSION_COOKIE = "rs_session"
CSRF_COOKIE = "rs_csrf"
CSRF_HEADER = "X-CSRF-Token"

_hasher = PasswordHasher()  # argon2-cffi defaults: Argon2id
_DUMMY_HASH = _hasher.hash("recallspring-dummy-password-for-timing")


# Each Argon2id hash takes 64 MiB and four threads (argon2-cffi defaults). Only a few run at once, so a burst of
# sign-in attempts waits here instead of using up the API's memory (2026-12-06).
HASH_SLOTS = 2
HASH_WAIT_SECONDS = 10.0
_hash_slots = threading.BoundedSemaphore(HASH_SLOTS)


@contextmanager
def _hash_slot() -> Iterator[None]:
    if not _hash_slots.acquire(timeout=HASH_WAIT_SECONDS):
        raise ApiError(429, "sign_in_busy", "Many sign-ins are being checked right now. Try again in a moment.")
    try:
        yield
    finally:
        _hash_slots.release()


def hash_password(password: str) -> str:
    with _hash_slot():
        return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    with _hash_slot():
        try:
            return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
        except (VerificationError, InvalidHashError):
            return False


def fold_username(name: str) -> str:
    """Sign-in names are one rule for everyone (ADR-016 §10, migration 0069): stored and compared in small letters,
    outer spaces dropped. "Ana.B" and "ana.b" are one account."""
    return name.strip().lower()


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def create_session(db: Session, user: User, ttl_hours: int) -> tuple[str, str, AuthSession]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    row = AuthSession(
        user_id=user.id,
        token_hash=sha256_hex(token),
        csrf_hash=sha256_hex(csrf),
        expires_at=datetime.now(UTC) + timedelta(hours=ttl_hours),
    )
    db.add(row)
    return token, csrf, row


def find_active_session(db: Session, token: str) -> AuthSession | None:
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == sha256_hex(token)))
    if row is None or row.revoked_at is not None or row.expires_at <= datetime.now(UTC):
        return None
    return row


class LoginRateLimiter:
    """In-process sliding-window limiter for failed logins: right only with one API process per server, which
    ``recallspring serve`` makes sure of (singleton.py, ADR-016 §4)."""

    def __init__(self, max_failures: int, window_seconds: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.max_failures = max_failures
        self.window = window_seconds
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._now = clock
        self._swept = clock()

    def _trim(self, key: str, now: float) -> deque[float]:
        q = self._failures.get(key, deque())
        while q and now - q[0] > self.window:
            q.popleft()
        if not q:
            self._failures.pop(key, None)  # a key without recent failures is forgotten (2026-12-06)
        return q

    def _sweep_if_due(self, now: float) -> None:
        """Once a window, forget every key whose failures are all older than the window, so one-off failures do
        not stay in memory until the same key comes back (2026-12-17). Caller holds the lock."""
        if now - self._swept < self.window:
            return
        self._swept = now
        for key in list(self._failures):
            self._trim(key, now)

    def blocked(self, key: str) -> bool:
        with self._lock:
            now = self._now()
            self._sweep_if_due(now)
            return len(self._trim(key, now)) >= self.max_failures

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = self._now()
            self._sweep_if_due(now)
            q = self._trim(key, now)
            q.append(now)
            self._failures[key] = q

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def sweep(self) -> None:
        """Forget every key without recent failures (a key is otherwise forgotten only when it comes again)."""
        with self._lock:
            now = self._now()
            self._swept = now
            for key in list(self._failures):
                self._trim(key, now)

    def __len__(self) -> int:
        return len(self._failures)
