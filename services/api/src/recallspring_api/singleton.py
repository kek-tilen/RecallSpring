"""One API process and one worker per server (ADR-016 §4, 2026-12-07).

At start ``recallspring serve`` and ``recallspring worker`` each take a PostgreSQL advisory lock (``api``, ``worker``)
on a connection of their own and keep it while they run. A second one waits up to a minute (during an update the old
process may still be stopping), then refuses to start and says why. Backups, migrations and the other CLI commands
take no lock.

Why it matters: some state lives in the process and is right only when there is one (the sign-in limits, the
per-learner request limit and drawing slots in limits.py, passkey prompts, the worker's server thread). Moving it to
PostgreSQL is a later step, taken only when one process is not enough.

If the database restarts, the connection and its lock are gone; ``keep`` (called every minute) takes the lock again,
and stops the process if another one took it meanwhile.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool

from .config import get_settings

log = logging.getLogger("recallspring.singleton")

WAIT_SECONDS = 60.0
KEEP_SECONDS = 60.0
WHAT = {"api": "API", "worker": "worker"}

_held: dict[str, Connection] = {}
_engine: Engine | None = None
_lock = threading.Lock()


class AlreadyRunning(SystemExit):
    def __init__(self, name: str) -> None:
        what = WHAT.get(name, name)
        super().__init__(
            f"Another RecallSpring {what} already runs against this database. One {what} per server (ADR-016): "
            "stop the other one first, or check that two installations do not share one database."
        )


def _db() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(get_settings().database_url, poolclass=NullPool)
    return _engine


def _try(name: str) -> Connection | None:
    conn = _db().connect()
    got = conn.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": f"recallspring:{name}"})
    if got.scalar():
        conn.commit()  # the lock is held by the session, not a transaction
        return conn
    conn.close()
    return None


def hold(
    name: str,
    wait: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] = print,
) -> None:
    """Take the lock for ``name`` or raise AlreadyRunning after ``wait`` seconds (default WAIT_SECONDS)."""
    wait = WAIT_SECONDS if wait is None else wait
    with _lock:
        if name in _held:
            return
        deadline = time.monotonic() + wait
        told = False
        while True:
            conn = _try(name)
            if conn is not None:
                _held[name] = conn
                return
            if time.monotonic() >= deadline:
                raise AlreadyRunning(name)
            if not told:
                what = WHAT.get(name, name)
                say(f"Waiting for another RecallSpring {what} on this database to stop (up to {wait:g} s)…")
                told = True
            sleep(1.0)


def keep(name: str) -> None:
    """Check the lock is still held; take it again after a lost connection. Raises AlreadyRunning when another
    process took it meanwhile."""
    with _lock:
        conn = _held.get(name)
        if conn is None:
            return
        try:
            conn.execute(text("SELECT 1"))
            conn.commit()
            return
        except Exception:  # noqa: BLE001 - the database restarted: the lock went with the connection
            log.warning("lost the %s lock with the database connection; taking it again", name)
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - already broken
                pass
            del _held[name]
        again = _try(name)
        if again is None:
            raise AlreadyRunning(name)
        _held[name] = again


def keep_in_background(name: str) -> threading.Thread:
    """The API: check the lock every minute in a daemon thread. Losing it to another process is logged loudly (the
    API keeps serving; the operator stops one of them)."""

    def run() -> None:
        while True:
            time.sleep(KEEP_SECONDS)
            try:
                keep(name)
            except AlreadyRunning as exc:
                log.critical("%s", exc.code)
                return
            except Exception:  # noqa: BLE001 - the database is down: try again in a minute
                log.warning("could not check the %s lock; the database may be restarting", name)

    thread = threading.Thread(target=run, name=f"singleton-{name}", daemon=True)
    thread.start()
    return thread


def release(name: str) -> None:
    """Tests and a clean shutdown: let go of the lock."""
    with _lock:
        conn = _held.pop(name, None)
        if conn is not None:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": f"recallspring:{name}"})
                conn.commit()
            finally:
                conn.close()
