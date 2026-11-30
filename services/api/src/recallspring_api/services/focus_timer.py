"""The Focus timer in sync across the learner's devices (2026-11-30, docs/06 → Focus).

Each device counts the seconds itself; RecallSpring keeps only the timer's state (when the phase ends, or the time
left while paused) and a change number. A device sends the change number it last saw with every change; an older
one is refused with 409 ``timer_changed`` and the saved state, so the first change wins and two devices never hold
two different blocks. Deterministic, no model calls. Finished blocks are saved as focus sessions, as before.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..models import Course, FocusTimer, User
from ..schemas import FocusTimerState

PAST = timedelta(days=8)  # a paused block may wait days; older times are a broken clock
FUTURE = timedelta(days=1)


def epoch_ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def view(timer: FocusTimer | None, now: datetime) -> dict[str, Any]:
    return {
        "revision": timer.revision if timer else 0,
        "state": timer.state if timer else None,
        "server_time": epoch_ms(now),
    }


def get(db: Session, user: User, *, for_update: bool = False) -> FocusTimer | None:
    stmt = select(FocusTimer).where(FocusTimer.user_id == user.id)
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def _check(state: FocusTimerState, now: datetime) -> None:
    lo, hi = epoch_ms(now - PAST), epoch_ms(now + FUTURE)
    for name in ("ends_at", "block_started_at", "running_since", "paused_at"):
        value = getattr(state, name)
        if value is not None and not lo <= value <= hi:
            raise ApiError(422, "timer_time_out_of_range", "A time in the timer is too far from now.", {"field": name})
    if state.status == "running" and (state.ends_at is None or state.running_since is None):
        raise ApiError(422, "timer_state_invalid", "A running timer needs its end time.")
    if state.remaining_ms > state.total_ms:
        raise ApiError(422, "timer_state_invalid", "The time left is longer than the phase.")


def _course_or_none(db: Session, user: User, state: FocusTimerState) -> str | None:
    """A course removed or unknown on this server is dropped, so a stale device cannot block the others."""
    if state.course_id is None:
        return None
    alive = db.scalar(
        select(Course.id).where(Course.id == state.course_id, Course.user_id == user.id, Course.deleted_at.is_(None))
    )
    return str(alive) if alive else None


def save(db: Session, user: User, base_revision: int, state: FocusTimerState, now: datetime) -> FocusTimer:
    _check(state, now)
    timer = get(db, user, for_update=True)
    current = timer.revision if timer else 0
    if base_revision != current:
        raise ApiError(
            409,
            "timer_changed",
            "The timer was changed on another device in the meantime.",
            details={"timer": view(timer, now)},
        )
    data = state.model_dump(mode="json")
    data["course_id"] = _course_or_none(db, user, state)
    if timer is None:
        timer = FocusTimer(user_id=user.id, state=data, revision=1, updated_at=now)
        db.add(timer)
        try:
            db.flush()
        except IntegrityError:  # another device created it at the same moment
            db.rollback()
            raise ApiError(
                409,
                "timer_changed",
                "The timer was changed on another device in the meantime.",
                details={"timer": view(get(db, user), now)},
            ) from None
    else:
        timer.state = data
        timer.revision = current + 1
        timer.updated_at = now
    return timer
