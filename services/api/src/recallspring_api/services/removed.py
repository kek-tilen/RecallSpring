"""The removed-for-good list (2026-12-07, reasons 2026-12-08): ids, never content, of everything removed for good,
kept outside the database and the backups (``removed_list_file``, one JSON object per line).

A backup taken before something was removed still holds it. Whole-instance recovery applies this journal before
the recovered database can open. One learner's restore (``services/learner_restore.py``) reads the list too, and the
reason decides:

* ``expired``: removed by the worker 30 days after it was deleted. Comes back only when the learner asks for it.
* ``delete_now``: the learner removed it with *Delete now*. Comes back only on the learner's own request and only
  when the operator passes ``--include-deleted-on-purpose`` (an exception, audited).
* ``account_deleted``: the account and everything of it. Never comes back.

What a learner's restore brought back is written as ``restored`` after its entries, so ``apply`` leaves it alone.
Deletion intent is flushed to disk before committing the database change. A failed database commit can leave an
intent for an already confirmed deletion, but a successful deletion cannot be missing from the journal.
Trimming records the oldest snapshot the remaining history can safely cover.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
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


@contextmanager
def _locked(target: Path) -> Iterator[None]:
    """The API and worker share this file. Keep the lock on a separate inode when replacing it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with _lock, target.with_name(f"{target.name}.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # closing the file releases the lock, including on an exception


def _sync_parent(target: Path) -> None:
    if os.name != "nt":
        fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _replace(target: Path, lines: Iterable[str]) -> None:
    """Write a complete journal under the caller's lock, then publish it atomically."""
    tmp = target.with_name(f".{target.name}.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.writelines(f"{line}\n" for line in lines)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    _sync_parent(target)


def _append(lines: list[str]) -> None:
    if not lines:
        return
    target = path()
    with _locked(target):
        if not target.exists():
            _replace(target, [json.dumps({"history_after": clock.now().isoformat()}), *lines])
        else:
            with target.open("a", encoding="utf-8", newline="\n") as f:
                f.write("".join(f"{line}\n" for line in lines))
                f.flush()
                os.fsync(f.fileno())
            _sync_parent(target)
    mirror()


def mirror() -> bool:
    """Refresh the journal's copy in the backup folder at once, not only with the next backup
    (2026-12-17): when the disk with the data and the journal is lost, the copy on the backup disk already names
    everything removed until that moment. Only into RecallSpring's own backup folder that holds a good backup (its
    marker is there and it is the disk it was on); never creates the folder. Never fails the removal itself."""
    if not get_settings().backup_enabled:
        return False
    try:
        root = backup.backup_root()
        if backup.folder_missing() or not (root / backup.FOLDER_MARKER).is_file():
            return False
        return copy_to(root / backup.JOURNAL_COPY)
    except OSError:
        log.warning("deletion journal: could not refresh its copy in the backup folder; the next backup copies it")
        return False


def start_backup_coverage(started: datetime) -> None:
    """If the journal is new, the backup about to be taken is the first one it covers."""
    target = path()
    with _locked(target):
        if target.exists():
            return
        floor = started - timedelta(microseconds=1)
        _replace(target, [json.dumps({"history_after": floor.isoformat()})])


def copy_to(dest: Path) -> bool:
    """Keep a copy of the journal with the backups (2026-12-17): when the disk with the data and the journal is
    lost, the whole server can still be recovered with what was removed until then. Written by every backup and
    every removal for good (mirror), always replaced whole. IDs only."""
    target = path()
    if dest.resolve() == target.resolve():  # the journal itself is kept in the backup folder
        return target.exists()
    with _locked(target):
        if not target.exists():
            return False
        raw = target.read_bytes()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")
    with tmp.open("wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)
    _sync_parent(dest)
    return True


def record(reason: str, table: str, ids: Iterable[tuple[uuid.UUID, uuid.UUID | None]]) -> int:
    """Flush the confirmed deletion to the journal before the database transaction commits."""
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


def _parse(raw: bytes, *, strict: bool = False) -> tuple[list[Entry], datetime | None]:
    out: list[Entry] = []
    floor = None
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            if n == 1 and isinstance(d, dict) and set(d) == {"history_after"}:
                floor = datetime.fromisoformat(d["history_after"])
                if floor.tzinfo is None:
                    raise ValueError("coverage timestamp has no time zone")
                continue
            at = datetime.fromisoformat(d["at"])
            if at.tzinfo is None or d["reason"] not in (*REASONS, RESTORED):
                raise ValueError("invalid removal record")
            out.append(
                Entry(
                    at,
                    d["reason"],
                    d["table"],
                    uuid.UUID(d["id"]),
                    uuid.UUID(d["user_id"]) if d.get("user_id") else None,
                )
            )
        except (ValueError, KeyError, TypeError):
            if strict:
                raise backup.BackupError(
                    "removal_history_invalid", f"The deletion journal has an invalid line ({n})."
                ) from None
            log.warning("removed-for-good list: line %d is not readable; skipped", n)
    return out, floor


def _current(entries: Iterable[Entry]) -> dict[tuple[str, uuid.UUID], Entry]:
    latest = {(e.table, e.id): e for e in entries}
    return {key: entry for key, entry in latest.items() if entry.reason != RESTORED}


def current() -> dict[tuple[str, uuid.UUID], Entry]:
    """What is removed for good now: the last word on each row, without what a restore brought back."""
    target = path()
    with _locked(target):
        return _current(_parse(target.read_bytes())[0]) if target.exists() else {}


def for_recovery(snapshot: datetime, source: Path | None = None) -> tuple[dict[tuple[str, uuid.UUID], Entry], str]:
    """Read the complete journal from the original instance or its independently kept copy. A copy is read without
    the journal's lock: it is only ever replaced whole, and it may be on a disk mounted read-only, where the lock
    file cannot be made (found in a restore rehearsal, 2026-12-17)."""
    target = source or path()
    try:
        if source is None or source.resolve() == path().resolve():
            with _locked(target):
                raw = target.read_bytes()
        else:
            raw = target.read_bytes()
    except OSError as exc:
        raise backup.BackupError(
            "removal_history_unavailable",
            "The original instance's deletion journal is required. Recover it, or use the copy kept with the backups "
            "(recovery/removed-for-good.jsonl in the backup folder) with --removed-list.",
        ) from exc
    if raw and not raw.endswith(b"\n"):
        raise backup.BackupError("removal_history_invalid", "The deletion journal has an incomplete final record.")
    entries, floor = _parse(raw, strict=True)
    if not entries and floor is None:
        raise backup.BackupError("removal_history_invalid", "The deletion journal has no records or coverage marker.")
    if snapshot <= (floor or clock.now() - timedelta(days=keep_days())):
        raise backup.BackupError(
            "removal_history_too_recent", "This snapshot predates the deletion journal's coverage."
        )
    tables = Base.metadata.tables
    if any(entry.table not in tables or "id" not in tables[entry.table].c for entry in entries):
        raise backup.BackupError("removal_history_invalid", "The deletion journal contains an unknown record type.")
    return _current(entries), hashlib.sha256(raw).hexdigest()


def keep_days() -> int:
    """As long as any copy can still hold what an entry names: the local backups, and the off-site copy in Azure
    (28 days plus 7 of soft delete) when it is set up; plus a week."""
    from .. import offsite

    days = backup.retention_days()
    days = days if days is not None else KEEP_DAYS_WITHOUT_BACKUPS
    return max(days, offsite.keep_days() or 0) + KEEP_EXTRA_DAYS


def copies_days() -> int | None:
    """What the delete dialogs say (2026-12-31): how long any copy this server makes can still hold something removed
    for good. With an off-site copy that is longer than the local backups, plus up to a day until the storage service
    cleans up. None when this server makes no backups."""
    from .. import offsite

    days = backup.retention_days()
    away = offsite.keep_days()
    return days if days is None or away is None else max(days, away + 1)


def trim() -> int:
    """Drop entries older than any backup can be (and ``restored`` marks with nothing left to cancel)."""
    target = path()
    with _locked(target):
        if not target.exists():
            return 0
        entries, floor = _parse(target.read_bytes(), strict=True)
        cutoff = clock.now() - timedelta(days=keep_days())
        keep = [e for e in entries if e.at >= cutoff]
        live = {(e.table, e.id) for e in keep if e.reason != RESTORED}
        keep = [e for e in keep if e.reason != RESTORED or (e.table, e.id) in live]
        dropped = len(entries) - len(keep)
        if not dropped:
            return 0
        if any(e.at < cutoff and e.reason != RESTORED for e in entries):
            floor = max(floor or cutoff, cutoff)
        header = [json.dumps({"history_after": floor.isoformat()})] if floor is not None else []
        _replace(target, [*header, *(e.line() for e in keep)])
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
