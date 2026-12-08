"""The removed-for-good list (2026-12-07, reasons 2026-12-08): ids, never content, of everything removed for good,
kept outside the database and the backups (``removed_list_file``, one JSON object per line).

A backup taken before something was removed still holds it. So whenever RecallSpring starts (the API and the worker),
everything on this list that is in the database again is removed again (``apply``): a restored backup never brings
back purged data or a deleted account. One learner's restore from a backup (``services/learner_restore.py``) reads
the list too, and the reason decides:

* ``expired``: removed by the worker 30 days after it was deleted. Comes back only when the learner asks for it.
* ``delete_now``: the learner removed it with *Delete now*. Comes back only on the learner's own request and only
  when the operator passes ``--include-deleted-on-purpose`` (an exception, audited).
* ``account_deleted``: the account and everything of it. Never comes back.

What a learner's restore brought back is written as ``restored`` after its entries, so ``apply`` leaves it alone.
Entries are written after the removal is committed: a crash between the two can leave one removal off the list
(the item stays removed in the database; only a later restore of an older backup could show it again). Entries are
kept as long as a backup can hold what they name (the backups' retention plus a week), then dropped.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from .. import backup, clock
from ..config import get_settings
from ..db import new_session
from ..models import Base

log = logging.getLogger(__name__)

REASONS = ("expired", "delete_now", "account_deleted")
RESTORED = "restored"
KEEP_EXTRA_DAYS = 7
KEEP_DAYS_WITHOUT_BACKUPS = 42  # backups off (or none yet): still long enough for a copy made elsewhere
_lock = threading.Lock()


@dataclass(frozen=True)
class Entry:
    at: datetime
    reason: str
    table: str
    id: uuid.UUID
    user_id: uuid.UUID | None

    def line(self) -> str:
        return json.dumps(
            {
                "at": self.at.isoformat(),
                "reason": self.reason,
                "table": self.table,
                "id": str(self.id),
                "user_id": str(self.user_id) if self.user_id else None,
            },
            separators=(",", ":"),
        )


def path() -> Path:
    return Path(get_settings().removed_list_file)


def _append(lines: list[str]) -> None:
    if not lines:
        return
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        with target.open("a", encoding="utf-8", newline="\n") as f:
            f.write("".join(f"{line}\n" for line in lines))
            f.flush()
            os.fsync(f.fileno())


def record(reason: str, table: str, ids: Iterable[tuple[uuid.UUID, uuid.UUID | None]]) -> int:
    """Add removed rows (``(id, user_id)``) of one table. Call after the removal is committed."""
    if reason not in REASONS:
        raise ValueError(reason)
    now = clock.now()
    lines = [Entry(now, reason, table, row_id, user_id).line() for row_id, user_id in ids]
    _append(lines)
    return len(lines)


def mark_restored(table: str, ids: Iterable[uuid.UUID]) -> None:
    """A learner's restore brought these back: ``apply`` must not remove them again."""
    now = clock.now()
    _append([Entry(now, RESTORED, table, row_id, None).line() for row_id in ids])


def _read() -> list[Entry]:
    try:
        raw = path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out: list[Entry] = []
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            out.append(
                Entry(
                    datetime.fromisoformat(d["at"]),
                    d["reason"],
                    d["table"],
                    uuid.UUID(d["id"]),
                    uuid.UUID(d["user_id"]) if d.get("user_id") else None,
                )
            )
        except (ValueError, KeyError, TypeError):
            log.warning("removed-for-good list: line %d is not readable; skipped", n)
    return out


def current() -> dict[tuple[str, uuid.UUID], Entry]:
    """What is removed for good now: the last word on each row, without what a restore brought back."""
    latest: dict[tuple[str, uuid.UUID], Entry] = {}
    for e in _read():
        latest[(e.table, e.id)] = e
    return {k: e for k, e in latest.items() if e.reason != RESTORED}


def keep_days() -> int:
    """As long as any copy can still hold what an entry names: the local backups, and the off-site copy in Azure
    (28 days plus 7 of soft delete) when it is set up; plus a week."""
    from .. import offsite

    days = backup.retention_days()
    days = days if days is not None else KEEP_DAYS_WITHOUT_BACKUPS
    return max(days, offsite.keep_days() or 0) + KEEP_EXTRA_DAYS


def trim() -> int:
    """Drop entries older than any backup can be (and ``restored`` marks with nothing left to cancel)."""
    entries = _read()
    if not entries:
        return 0
    cutoff = clock.now() - timedelta(days=keep_days())
    keep = [e for e in entries if e.at >= cutoff]
    live = {(e.table, e.id) for e in keep if e.reason != RESTORED}
    keep = [e for e in keep if e.reason != RESTORED or (e.table, e.id) in live]
    dropped = len(entries) - len(keep)
    if dropped:
        target = path()
        tmp = target.with_name(f".{target.name}.tmp")
        with _lock:
            tmp.write_text("".join(f"{e.line()}\n" for e in keep), encoding="utf-8", newline="\n")
            os.replace(tmp, target)
    return dropped


def apply() -> dict[str, int]:
    """Remove again everything on the list that is in the database (after a backup was restored). Safe to run at
    any time: rows that are not there are skipped. Returns rows removed per table."""
    from .purge import execute, plan, purge_account, remove_files  # purge records into this list

    wanted: dict[str, list[uuid.UUID]] = {}
    for (table, row_id), _ in current().items():
        wanted.setdefault(table, []).append(row_id)
    done: dict[str, int] = {}
    tables = Base.metadata.tables
    for table_name, ids in wanted.items():
        table = tables.get(table_name)
        if table is None or "id" not in table.c:
            continue
        with new_session() as db:
            present = list(db.scalars(select(table.c.id).where(table.c.id.in_(ids))))
        if not present:
            continue
        for row_id in present:
            with new_session() as db:
                if table_name == "users":
                    rows, files = purge_account(db, row_id)
                else:
                    rows, files = execute(db, plan(table, table.c.id == row_id))
                db.commit()
            files.listed = []  # already on the list
            remove_files(files)
            done[table_name] = done.get(table_name, 0) + rows
    if done:
        log.warning("removed again after a restore (removed-for-good list): %s", done)
    return done


def reasons_for(table: str, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The reason each of these rows was removed for good (only those on the list)."""
    listed = current()
    return {i: listed[(table, i)].reason for i in ids if (table, i) in listed}


def view() -> dict[str, Any]:
    entries = current()
    by_reason: dict[str, int] = {r: 0 for r in REASONS}
    for e in entries.values():
        by_reason[e.reason] = by_reason.get(e.reason, 0) + 1
    return {"entries": len(entries), "by_reason": by_reason, "keep_days": keep_days()}
