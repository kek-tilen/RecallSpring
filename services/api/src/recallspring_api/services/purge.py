"""Removing for good (ADR-016 §2, 2026-12-07).

Deleting stays reversible: a deleted course, file, note, exam, fact, chat or Focus block waits in *Recently deleted*
for 30 days. Then it is removed for good, with everything that hangs on it, by the worker (``run_due``), or at once
when the learner chooses *Delete now* there (``purge_items``). *Delete my account* removes everything of the account
(``purge_account``). Never offered to an assistant: no connector tool reaches this module.

**What goes with a row** follows the database's own foreign keys, so a new table is covered without a list to keep
up to date: a row that cannot exist without the removed one (a ``NOT NULL`` reference) is removed too; an optional
reference (``NULL`` allowed) is cleared and the referring row stays (a question made from a deleted file stays, its
link to the file is gone). Two owners take everything that names them: a course (``course_id``) and an account
(``user_id``). ``study_target_scope`` rows always go with what they name (a cleared reference would widen the exam's
scope).

**What stays:** the audit and the learning events of removed rows keep their kind and time, not their content
(``details`` and ``payload`` are emptied). A stored file is removed when no row of the same learner refers to it any
more (files are stored per learner and content); a page or waveform cache when no learner has that content any more.
Backups keep a copy until the backups that hold it expire (``backup.retention_days``); the removed-for-good list
(``services/removed.py``) keeps the ids, so a restored backup never brings it back by itself.
"""

from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Column, ColumnElement, String, Table, delete, func, literal, or_, select, text, update
from sqlalchemy.orm import Session, aliased

from .. import clock
from ..config import get_settings
from ..db import new_session
from ..errors import ApiError
from ..ingest.storage import blob_path, render_key
from ..models import (
    AiConversation,
    AuditEvent,
    AuthSession,
    Base,
    Course,
    Fact,
    FocusSession,
    IdempotencyRecord,
    Job,
    LearningEvent,
    Note,
    Source,
    StudyTarget,
    User,
)
from . import invitation_requests, oauth, removed, shadow
from .deleted import RESTORE_DAYS, freed_bytes, recently_deleted
from .events import audit

log = logging.getLogger(__name__)

IDEMPOTENCY_HOURS = 24
# The Data Retention & Deletion Policy (recallspring.org/retention/, 2026-12-08): a sign-in record goes 30 days after it
# expired or was signed out; audit entries of no account (a removed account, the server's own work) after 12 months.
# A learner's own History (actor = the learner) stays as long as the account.
SESSION_KEEP_DAYS = 30
AUDIT_KEEP_DAYS = 365
ALWAYS_WITH_PARENT = {"study_target_scope"}
MAX_CONDITIONS = 2000  # a guard: the plan of the largest case (an account) has a few hundred

# What Recently deleted calls each kind (services/deleted.py), and its table.
KINDS: dict[str, Any] = {
    "course": Course,
    "file": Source,
    "note": Note,
    "exam": StudyTarget,
    "fact": Fact,
    "chat": AiConversation,
    "focus": FocusSession,
}


# ---------------------------------------------------------------- the plan: which rows go


def _references() -> dict[str, list[tuple[Table, Column[Any]]]]:
    out: dict[str, list[tuple[Table, Column[Any]]]] = {}
    for table in Base.metadata.sorted_tables:
        for fk in table.foreign_keys:
            out.setdefault(fk.column.table.name, []).append((table, fk.parent))
    return out


def _goes_with(parent: Table, child: Table, column: Column[Any]) -> bool:
    """Whether a row of ``child`` that refers to a removed ``parent`` row is removed too (else the reference is
    cleared)."""
    if child is parent:
        return not column.nullable  # a row pointing at another of its kind (a retake, a copy) only loses the link
    if child.name in ALWAYS_WITH_PARENT:
        return True
    if parent.name == "users" and (
        column.name == "user_id" or (child.name, column.name) == ("audit_events", "actor_id")
    ):
        return True
    if parent.name == "courses" and column.name == "course_id":
        return True
    return not column.nullable


@dataclass
class Plan:
    """For each table the conditions (OR-ed) that pick the rows to remove."""

    where: dict[str, list[ColumnElement[bool]]] = field(default_factory=dict)

    def condition(self, name: str) -> ColumnElement[bool]:
        return or_(*self.where[name])

    def ids(self, name: str) -> Any:
        table = Base.metadata.tables[name]
        return select(table.c.id).where(self.condition(name))


def plan(root: Table, where: ColumnElement[bool]) -> Plan:
    refs = _references()
    result = Plan({root.name: [where]})
    whole: set[str] = set()  # tables whose rows go by the account alone (user_id): no other path is needed
    queue: list[tuple[Table, ColumnElement[bool]]] = [(root, where)]
    count = 1
    while queue:
        parent, cond = queue.pop(0)
        if "id" not in parent.c:
            continue
        for child, column in refs.get(parent.name, []):
            if child is parent or not _goes_with(parent, child, column) or child.name in whole:
                continue
            child_cond = column.in_(select(parent.c.id).where(cond))
            if parent.name == "users" and column.name == "user_id":
                result.where[child.name] = [child_cond]
                whole.add(child.name)
            else:
                result.where.setdefault(child.name, []).append(child_cond)
            queue.append((child, child_cond))
            count += 1
            if count > MAX_CONDITIONS:  # pragma: no cover - a schema change that loops; stop rather than hang
                raise RuntimeError("purge plan too large")
    return result


# ---------------------------------------------------------------- files


@dataclass
class Files:
    blobs: dict[str, int] = field(default_factory=dict)  # storage key -> size
    renders: set[tuple[uuid.UUID, str]] = field(default_factory=set)  # (learner, digest): see render_key
    transcriptions: set[uuid.UUID] = field(default_factory=set)
    accounts: set[uuid.UUID] = field(default_factory=set)
    # For the removed-for-good list (services/removed.py), written once the removal is committed:
    # (reason, table, row id, learner).
    listed: list[tuple[str, str, uuid.UUID, uuid.UUID | None]] = field(default_factory=list)

    def merge(self, other: Files) -> None:
        self.blobs.update(other.blobs)
        self.renders |= other.renders
        self.transcriptions |= other.transcriptions
        self.accounts |= other.accounts
        self.listed += other.listed


def _files_of(db: Session, p: Plan) -> Files:
    files = Files()
    if "sources" in p.where:
        for key, uid, sha, size in db.execute(
            select(Source.storage_key, Source.user_id, Source.sha256, func.max(Source.byte_size))
            .where(Source.id.in_(p.ids("sources")))
            .group_by(Source.storage_key, Source.user_id, Source.sha256)
        ):
            files.blobs[key] = int(size or 0)
            files.renders.add((uid, sha))
    if "transcriptions" in p.where:
        table = Base.metadata.tables["transcriptions"]
        files.transcriptions = set(db.scalars(select(table.c.id).where(p.condition("transcriptions"))))
    return files


def _remove(path: Path) -> int:
    """Remove a file or folder; returns the bytes it held."""
    try:
        if path.is_dir():
            size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
            shutil.rmtree(path, ignore_errors=True)
            return size
        size = path.stat().st_size
        path.unlink()
        return size
    except FileNotFoundError:
        return 0


def record_removals(files: Files) -> None:
    """Make confirmed deletions durable outside the database before committing them."""
    by_reason: dict[tuple[str, str], list[tuple[uuid.UUID, uuid.UUID | None]]] = {}
    for reason, table, row_id, user_id in files.listed:
        by_reason.setdefault((reason, table), []).append((row_id, user_id))
    for (reason, table), rows in by_reason.items():
        removed.record(reason, table, rows)


def remove_files(files: Files) -> int:
    """After the rows are gone (committed), remove what no row needs any more."""
    settings = get_settings()
    freed = 0
    with new_session() as db:
        for key in files.blobs:
            if db.scalar(select(Source.id).where(Source.storage_key == key).limit(1)) is None:
                try:
                    freed += _remove(blob_path(key))
                except ValueError:  # pragma: no cover - not a storage key
                    log.warning("purge: skipped an invalid storage key")
        cloud = settings.deployment == "cloud"
        for uid, sha in files.renders:
            still = select(Source.id).where(Source.sha256 == sha)
            if cloud:  # each learner has their own pages (render_key)
                still = still.where(Source.user_id == uid)
            if db.scalar(still.limit(1)) is None:
                name = render_key(uid, sha)
                for path in (settings.storage_dir / "renders" / name[:2]).glob(f"{name}.*"):
                    freed += _remove(path)
    for tid in files.transcriptions:
        freed += _remove(settings.storage_dir / "transcription" / str(tid))
    for uid in files.accounts:
        for sub in ("", "exports", "imports", "anki"):
            folder = settings.storage_dir / sub / str(uid) if sub else settings.storage_dir / str(uid)
            freed += _remove(folder)
        for secret in Path(settings.secrets_dir).glob(f"*{uid}*"):
            _remove(secret)
    return freed


# ---------------------------------------------------------------- carrying out a plan


def execute(db: Session, p: Plan) -> tuple[int, Files]:
    """Remove the rows of the plan (not committed). Returns how many rows went and the files to check after commit."""
    files = _files_of(db, p)
    tables = Base.metadata.tables
    refs = _references()
    with_ids = [name for name in p.where if "id" in tables[name].c]
    # The audit and the learning events keep kind and time, not content.
    for name in with_ids:
        db.execute(
            update(AuditEvent)
            .where(AuditEvent.target_id.in_(p.ids(name)))
            .values(details=text("'{}'::jsonb"))
            .execution_options(synchronize_session=False)
        )
        if name != "learning_events":
            db.execute(
                update(LearningEvent)
                .where(LearningEvent.entity_id.in_(p.ids(name)))
                .values(payload=text("'{}'::jsonb"))
                .execution_options(synchronize_session=False)
            )
    # Optional references to removed rows are cleared (the referring rows stay).
    for name in with_ids:
        parent = tables[name]
        for child, column in refs.get(name, []):
            if _goes_with(parent, child, column) and child is not parent:
                continue
            if column.nullable:
                db.execute(update(child).where(column.in_(p.ids(name))).values({column.name: None}))
    # Background work for removed files does not run.
    if "sources" in p.where:
        source_ids = select(func.cast(Source.id, String)).where(Source.id.in_(p.ids("sources")))
        db.execute(delete(Job).where(Job.payload["source_id"].astext.in_(source_ids)))
    removed = 0
    for table in reversed(Base.metadata.sorted_tables):  # what refers to a row goes before the row
        if table.name in p.where:
            removed += db.execute(delete(table).where(p.condition(table.name))).rowcount or 0
    return removed, files


def _purge(db: Session, model: Any, where: ColumnElement[bool]) -> tuple[int, Files]:
    return execute(db, plan(model.__table__, where))


# ---------------------------------------------------------------- Delete now (the learner)


@dataclass
class Result:
    items: int
    rows: int
    freed_bytes: int


def purge_items(
    db: Session, user: User, items: Iterable[tuple[str, uuid.UUID]] | None, request_id: str | None
) -> tuple[Result, Files]:
    """Delete now: the given Recently deleted items (or all of them when ``items`` is None) go for good. Only rows
    of this learner that are already deleted qualify (404 otherwise). Not committed; files after commit."""
    if items is None:
        chosen = [(i["type"], uuid.UUID(i["id"])) for i in recently_deleted(db, user)["items"]]
    else:
        chosen = list(items)
    files, rows = Files(), 0
    for kind, item_id in chosen:
        model = KINDS.get(kind)
        row = db.get(model, item_id) if model is not None else None
        if row is None or row.user_id != user.id or row.deleted_at is None:
            raise ApiError(404, "not_found", "That item is not in Recently deleted any more.")
    estimate = freed_bytes(db, user, chosen)
    for kind, item_id in chosen:
        model = KINDS[kind]
        if db.scalar(select(model.id).where(model.id == item_id)) is None:  # already gone with its course
            continue
        ids = [item_id]
        if kind == "file":  # a recording's transcript was deleted with it and goes with it
            t = aliased(Source)
            stamp = select(Source.deleted_at).where(Source.id == item_id).scalar_subquery()
            ids += list(
                db.scalars(
                    select(t.id).where(
                        t.id == select(Source.transcript_source_id).where(Source.id == item_id).scalar_subquery(),
                        t.deleted_at == stamp,
                    )
                )
            )
        n, f = _purge(db, model, model.__table__.c.id.in_(ids))
        rows += n
        f.listed += [("delete_now", model.__tablename__, i, user.id) for i in ids]
        files.merge(f)
        audit(
            db,
            actor_id=user.id,
            action="deleted.purged",
            target_type=kind,
            details={"kind": kind, "rows": n},
            request_id=request_id,
        )
    # Write replays may hold the removed text: a learner's own records of earlier requests go too.
    db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.user_id == user.id))
    return Result(items=len(chosen), rows=rows, freed_bytes=estimate), files


# ---------------------------------------------------------------- accounts


def purge_account(db: Session, user_id: uuid.UUID) -> tuple[int, Files]:
    """Everything of the account, the row itself last (not committed)."""
    rows, files = execute(db, plan(User.__table__, User.__table__.c.id == user_id))
    files.accounts.add(user_id)
    files.listed.append(("account_deleted", "users", user_id, user_id))
    # The audit keeps only that an account was deleted and when (ADR-016 §3, 2026-12-17): the operator's
    # own entries about this account (suspended, resumed, sign-in link) lose the account's id as well as details.
    db.execute(
        update(AuditEvent)
        .where(AuditEvent.target_type == "user", AuditEvent.target_id == user_id)
        .values(target_id=None, details=text("'{}'::jsonb"))
        .execution_options(synchronize_session=False)
    )
    audit(db, actor_id=None, action="account.removed", target_type="user")
    return rows, files


# ---------------------------------------------------------------- the worker


def run_due() -> dict[str, int]:
    """Worker: accounts waiting to be removed, rows deleted more than 30 days ago, write replays older than 24 hours,
    sign-in records 30 days after they ended and audit entries of no account after 12 months.
    Each in its own transaction; files after each commit. Safe to run again at any time."""
    done = {"accounts": 0, "rows": 0, "freed_bytes": 0, "replays": 0}
    with new_session() as db:
        waiting = list(db.scalars(select(User.id).where(User.deleted_at.is_not(None))))
    for user_id in waiting:
        with new_session() as db:
            rows, files = purge_account(db, user_id)
            record_removals(files)
            db.commit()
        done["accounts"] += 1
        done["rows"] += rows
        done["freed_bytes"] += remove_files(files)
    cutoff = clock.now() - timedelta(days=RESTORE_DAYS)
    for model in _soft_deleted_models():
        with new_session() as db:
            if db.scalar(select(literal(1)).where(model.deleted_at < cutoff).limit(1)) is None:
                continue
            owner = model.__table__.c.user_id if "user_id" in model.__table__.c else literal(None)
            expired = list(db.execute(select(model.id, owner).where(model.deleted_at < cutoff)))
            rows, files = _purge(db, model, model.__table__.c.deleted_at < cutoff)
            files.listed += [("expired", model.__tablename__, i, u) for i, u in expired]
            if rows:
                audit(
                    db, actor_id=None, action="deleted.expired", target_type=model.__tablename__, details={"rows": rows}
                )
            record_removals(files)
            db.commit()
        done["rows"] += rows
        done["freed_bytes"] += remove_files(files)
    with new_session() as db:
        old = clock.now() - timedelta(hours=IDEMPOTENCY_HOURS)
        done["replays"] = db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.created_at < old)).rowcount or 0
        db.commit()
    with new_session() as db:  # sign-in records and audit entries past the retention policy
        ended = clock.now() - timedelta(days=SESSION_KEEP_DAYS)
        done["sessions"] = (
            db.execute(
                delete(AuthSession).where(or_(AuthSession.expires_at < ended, AuthSession.revoked_at < ended))
            ).rowcount
            or 0
        )
        old_audit = clock.now() - timedelta(days=AUDIT_KEEP_DAYS)
        done["audit"] = (
            db.execute(
                delete(AuditEvent).where(AuditEvent.actor_id.is_(None), AuditEvent.occurred_at < old_audit)
            ).rowcount
            or 0
        )
        db.commit()
    with new_session() as db:  # sign-ins of assistants (ADR-016 §9): old requests, tokens and registrations
        tidied = oauth.tidy(db)
        invitation_requests.expire(db, clock.now())
        done["compared"] = shadow.forget_unwanted(db)
        db.commit()
    if any(tidied.values()):
        log.info("oauth tidy: %s", tidied)
    done["listed_dropped"] = removed.trim()
    if done["accounts"] or done["rows"]:
        log.info("purge: %s", done)
    return done


def _soft_deleted_models() -> list[Any]:
    """Every model with a ``deleted_at`` but the account itself (removed by ``purge_account``)."""
    return [m.class_ for m in Base.registry.mappers if "deleted_at" in m.class_.__table__.c and m.class_ is not User]
