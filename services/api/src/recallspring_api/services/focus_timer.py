"""The Focus timer in sync across the learner's devices (2026-11-30, docs/06 → Focus).

Each device counts the seconds itself; RecallSpring keeps only the timer's state (when the phase ends, or the time
left while paused) and a change number. A device sends the change number it last saw with every change; an older
one is refused with 409 ``timer_changed`` and the saved state, so the first change wins and two devices never hold
two different blocks. Deterministic, no model calls. Finished blocks are saved as focus sessions, as before.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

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


# ---------------------------------------------------------------- the assistant's actions (2026-12-06)
#
# The same steps a device takes (apps/web/src/pomodoro.ts: start, pause, advance, focusOn, reset), done on the server
# so an assistant can start, pause, resume or stop the shared timer. Devices see the change through the change number
# and follow it. A finished or stopped focus block with at least a minute of focus is saved as a focus session under
# the block's own id, so a device that saves the same block later gets the same session back.

DEFAULT_LENGTHS: dict[str, Any] = {"focus": 45, "short": 10, "long": 15, "rounds": 4, "auto_start": False}
MIN_LOGGED_MS = 60_000
TimerAction = Literal["start", "pause", "resume", "stop"]


def _initial(lengths: dict[str, Any], course_id: str | None) -> dict[str, Any]:
    total = lengths["focus"] * 60_000
    return {
        "phase": "focus", "round": 1, "status": "idle", "total_ms": total, "remaining_ms": total, "ends_at": None,
        "block_id": None, "block_started_at": None, "focused_ms": 0, "running_since": None, "paused_at": None,
        "course_id": course_id, "lengths": dict(lengths),
    }  # fmt: skip


def _remaining(s: dict[str, Any], now: int) -> int:
    if s["status"] == "running" and s["ends_at"] is not None:
        return max(0, s["ends_at"] - now)
    return int(s["remaining_ms"])


def _focused(s: dict[str, Any], now: int) -> int:
    if s["phase"] != "focus":
        return 0
    running = s["status"] == "running" and s["running_since"] is not None
    return int(s["focused_ms"]) + (now - s["running_since"] if running else 0)


def _start(s: dict[str, Any], now: int) -> dict[str, Any]:
    if s["status"] == "running":
        return s
    first = s["phase"] == "focus" and s["block_id"] is None
    return {
        **s, "status": "running", "ends_at": now + s["remaining_ms"], "running_since": now, "paused_at": None,
        "block_id": str(uuid.uuid4()) if first else s["block_id"],
        "block_started_at": now if first else s["block_started_at"],
    }  # fmt: skip


def _pause(s: dict[str, Any], now: int) -> dict[str, Any]:
    if s["status"] != "running":
        return s
    return {
        **s, "status": "paused", "remaining_ms": _remaining(s, now), "ends_at": None,
        "focused_ms": _focused(s, now), "running_since": None, "paused_at": now,
    }  # fmt: skip


def _enter(s: dict[str, Any], phase: str, round_: int) -> dict[str, Any]:
    total = s["lengths"][phase] * 60_000
    return {
        **s, "phase": phase, "round": round_, "status": "idle", "total_ms": total, "remaining_ms": total,
        "ends_at": None, "running_since": None, "paused_at": None, "block_id": None, "block_started_at": None,
        "focused_ms": 0,
    }  # fmt: skip


def _after(s: dict[str, Any]) -> tuple[str, int]:
    rounds = s["lengths"]["rounds"]
    if s["phase"] == "focus":
        return ("long" if s["round"] >= rounds else "short", s["round"])
    return ("focus", 1 if s["phase"] == "long" else min(s["round"] + 1, rounds))


def _log(db: Session, user: User, s: dict[str, Any], at: int, completed: bool, request_id: str | None) -> dict | None:
    """Save a focus block the way a device would (pomodoro.ts logFor); None when there is nothing to save."""
    from ..models import FocusSession
    from .events import learning_event

    if s["phase"] != "focus" or s["block_id"] is None or s["block_started_at"] is None:
        return None
    if s["status"] == "paused" and s["paused_at"] is not None:
        at = min(at, max(s["paused_at"], s["block_started_at"]))
    focused = min(_focused(s, at), at - s["block_started_at"])
    if focused < MIN_LOGGED_MS:
        return None
    block = uuid.UUID(s["block_id"])
    found = db.scalar(
        select(FocusSession).where(FocusSession.user_id == user.id, FocusSession.client_session_id == block)
    )
    if found is None:
        found = FocusSession(
            user_id=user.id,
            course_id=uuid.UUID(s["course_id"]) if s["course_id"] else None,
            client_session_id=block,
            started_at=datetime.fromtimestamp(s["block_started_at"] / 1000, UTC),
            ended_at=datetime.fromtimestamp(at / 1000, UTC),
            planned_minutes=min(240, max(1, round(s["total_ms"] / 60_000))),
            focused_seconds=min(14_400, focused // 1000),
            completed=completed,
        )
        db.add(found)
        db.flush()
        learning_event(
            db,
            user_id=user.id,
            entity_type="focus_session",
            entity_id=found.id,
            event_type="focus.completed" if completed else "focus.stopped",
            payload={
                "minutes": round(found.focused_seconds / 60),
                "planned_minutes": found.planned_minutes,
                "course_id": s["course_id"],
                "origin": "connector",
            },
            request_id=request_id,
        )
    return {"minutes": round(found.focused_seconds / 60), "completed": found.completed}


def _settle(db: Session, user: User, s: dict[str, Any], now: int, request_id: str | None) -> tuple[dict, list]:
    """A phase whose time ran out while no device was open ends now, as on a device (saved as completed)."""
    logs: list[dict] = []
    for _ in range(24):  # with auto start, several phases may have passed
        if s["status"] != "running" or s["ends_at"] is None or s["ends_at"] > now:
            break
        ended = s["ends_at"]
        if (log := _log(db, user, s, ended, True, request_id)) is not None:
            logs.append(log)
        s = _enter(s, *_after(s))
        if s["lengths"].get("auto_start"):
            s = _start(s, ended)
    return s, logs


def act(
    db: Session, user: User, action: TimerAction, course_id: uuid.UUID | None, now: datetime, request_id: str | None
) -> dict[str, Any]:
    """Start (a focus block, ending a break early; with ``course_id`` it counts for that course), pause, resume
    or stop the shared timer. Stop goes back to the first block and keeps a focus block of at least a minute."""
    timer = get(db, user, for_update=True)
    at = epoch_ms(now)
    course = None
    if course_id is not None:
        course = db.scalar(
            select(Course).where(Course.id == course_id, Course.user_id == user.id, Course.deleted_at.is_(None))
        )
        if course is None:
            raise ApiError(404, "course_not_found", "Course not found.")
    s = dict(timer.state) if timer else _initial(DEFAULT_LENGTHS, None)
    s, logs = _settle(db, user, s, at, request_id)
    if action == "start":
        if s["phase"] != "focus":
            s = _enter(s, *_after(s))  # a break is ended early; breaks are never saved
        if course is not None:
            s = {**s, "course_id": str(course.id)}
        s = _start(s, at)
    elif action == "pause":
        s = _pause(s, at)
    elif action == "resume":
        if s["status"] == "paused":
            s = _start(s, at)
    else:
        if (log := _log(db, user, s, at, False, request_id)) is not None:
            logs.append(log)
        s = _initial(s["lengths"], s["course_id"])
    timer = save(db, user, timer.revision if timer else 0, FocusTimerState.model_validate(s), now)
    db.flush()
    return {**status_view(db, user, timer.state, now), "saved_blocks": logs}


def status_view(db: Session, user: User, state: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    """The timer in words for an assistant: phase, minutes left, focus so far and the course."""
    from . import focus

    at = epoch_ms(now)
    today = focus.summary(db, user, now)["today"]
    if not state:
        return {"status": "idle", "phase": "focus", "focused_today_minutes": today["minutes"], "course": None}
    title = None
    if state.get("course_id"):
        title = db.scalar(select(Course.title).where(Course.id == state["course_id"], Course.user_id == user.id))
    left = _remaining(state, at)
    over = state["status"] == "running" and left == 0
    return {
        "status": "time_up" if over else state["status"],
        "phase": state["phase"],
        "round": state["round"],
        "rounds": state["lengths"]["rounds"],
        "minutes_left": round(left / 60_000, 1),
        "focused_minutes_this_block": round(_focused(state, at) / 60_000, 1),
        "course": {"id": state["course_id"], "title": title} if state.get("course_id") else None,
        "focused_today_minutes": today["minutes"],
    }
