"""Restore one learner from a backup (2026-12-08): ``recallspring restore-learner``, run by the operator.

A backup is opened only for this: its dump goes into a throwaway database (``<db>_restore_learner``, brought to the
current structure with the migrations), the encrypted copy only with the recovery key read from stdin (kept in
memory). From there only rows of the one learner are read:

* **one course** (the request names it) with everything that hangs on it, or **everything of the learner**;
* only what is **missing** now: a row that exists is never changed or replaced;
* never what the removed-for-good list (services/removed.py) says the learner removed with *Delete now*, unless the
  learner said so in the request and the operator passes ``include_deleted_on_purpose``; never a deleted account;
* never sign-ins, tokens, passkeys, keys, connections, usage, jobs, the audit, exports or derived caches (``SKIP``);
* rows that were already deleted when the backup was made stay out, except what was deleted together with the
  course asked for (it comes back with it).

A required reference to something that is neither here nor coming back drops the row; an optional one is cleared.
A course whose name is taken now comes back as "<name> (restored)". Review dates and fact schedules are worked out
again from what came back (deterministic, no model). Uploaded files the rows need are copied from the backup,
checked against their SHA-256. A dry run does all of it in a transaction that is rolled back, so it reports exactly
what ``apply`` would do. The space allowance may be exceeded (the learner's own data; they are told as usual).
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pyrage
from pyrage import x25519
from sqlalchemy import Table, create_engine, func, select, text, tuple_
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .. import backup, clock
from ..db import new_session
from ..errors import ApiError
from ..ingest.storage import blob_path
from ..models import Base, Concept, Course, Fact, RestoreRequest, ReviewState, User
from . import facts as facts_svc
from . import removed, restore_requests, reviews
from .purge import Plan, plan

log = logging.getLogger(__name__)

SCRATCH_SUFFIX = "_restore_learner"
# Never brought back: who may sign in and with what, keys and connections, usage and limits, the server's own work,
# the audit (it stays as it is), exports (short-lived files), derived caches (worked out again) and the requests.
SKIP = {
    "users",
    "auth_sessions",
    "connector_tokens",
    "connector_usage",
    "passkeys",
    "second_steps",
    "recovery_codes",
    "second_step_removals",
    "suspensions",
    "sign_in_links",
    "account_notices",
    "mail_codes",
    "mail_messages",
    "invitations",
    "open_sign_up",
    "sign_ups",
    "used_checks",
    "server_messages",
    "server_message_closes",
    "transcriber_nodes",
    "idempotency_records",
    "jobs",
    "audit_events",
    "exports",
    "drive_connections",
    "drive_items",
    "ai_grading_connections",
    "ai_grading_models",
    "ai_grading_settings",
    "ai_usage_ledger",
    "ai_ghost_usage",
    "oauth_clients",
    "oauth_grants",
    "oauth_tokens",
    "oauth_requests",
    "review_state",
    "review_shadow",
    "transcriptions",
    "transcription_pieces",
    "focus_timers",
    "change_proposals",
    "restore_requests",
}
COUNTED = {  # what the learner reads: table -> name
    "notes": "notes",
    "sources": "files",
    "attempts": "answers",
    "concepts": "concepts",
    "questions": "questions",
    "facts": "facts",
    "study_targets": "exams",
}


class RestoreError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- opening a backup


@dataclass
class Opened:
    folder: Path
    taken_at: datetime
    engine: Engine
    files: dict[str, Path]  # storage key -> file in the backup (sealed or plain)
    identity: x25519.Identity | None


def snapshot_time(name: str) -> datetime:
    return datetime.strptime(name, backup.STAMP).replace(tzinfo=UTC)


def snapshots_in(root: Path | None = None) -> list[Path]:
    """The backup folder's snapshots, or those of another folder laid out the same way (``--backups``: e.g. a
    weekly copy downloaded from Azure, offsite.py), oldest first."""
    if root is None:
        return backup.snapshots()
    folder = root / "snapshots"
    if not folder.is_dir():
        raise RestoreError("no_snapshot", f"{root} holds no backups (no snapshots folder).")
    return sorted(p for p in folder.iterdir() if p.is_dir() and backup.SNAPSHOT_RE.match(p.name))


def choose(value: str, root: Path | None = None) -> Path:
    """A snapshot by its name (20261126-030000) or a date (2026-11-26: the newest of that day)."""
    names = snapshots_in(root)
    if not names:
        raise RestoreError("no_snapshot", f"There is no backup in {root or backup.backup_root()} yet.")
    for p in names:
        if p.name == value:
            return p
    day = value.replace("-", "")
    same_day = [p for p in names if p.name.startswith(day) and len(day) == 8]
    if same_day:
        return same_day[-1]
    raise RestoreError("no_snapshot", f"No backup called {value}; see `recallspring backup-status`.")


def _scratch_name() -> str:
    database = backup._db_url().database or ""  # noqa: SLF001 - same package
    name = f"{database}{SCRATCH_SUFFIX}"
    if not backup.NAME_RE.match(name) or len(name) > 63:
        raise RestoreError("invalid_name", "The database name cannot be used for a restore.")
    return name


@contextmanager
def opened(folder: Path, key_text: str | None) -> Iterator[Opened]:
    """The backup in a throwaway database (dropped afterwards), at the current structure."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    tools = backup.find_tools()
    if tools is None:
        raise RestoreError("no_pg_dump", "pg_restore was not found (not on PATH and RS_BACKUP_PG_BIN is not set).")
    identity = None
    if manifest.get("encrypted"):
        if not key_text:
            raise RestoreError("key_needed", "This backup is encrypted: pipe the recovery key in with --identity -.")
        try:
            identity = backup.identity_from_text(key_text, manifest)
        except backup.BackupError as exc:
            raise RestoreError(exc.code, exc.message) from exc
    work = Path(tempfile.mkdtemp(prefix="restore-learner-", dir=backup._work_dir()))  # noqa: SLF001
    url = backup._db_url()  # noqa: SLF001
    name = _scratch_name()
    admin = backup._admin_engine(url)  # noqa: SLF001
    engine: Engine | None = None
    try:
        root = folder.parent.parent
        if identity is not None:
            dump = work / "db.dump"
            try:
                pyrage.decrypt_file(str(folder / backup.DUMP_SEALED), str(dump), [identity])
                secret = json.loads(pyrage.decrypt((folder / backup.SECRET_MANIFEST).read_bytes(), [identity]))
            except (pyrage.DecryptError, OSError, ValueError) as exc:
                raise RestoreError("decrypt_failed", "The backup could not be decrypted; it may be damaged.") from exc
            files = {key: root / "sealed" / sealed for sealed, key in secret["files"].items()}
        else:
            dump = folder / "db.dump"
            files = {key: root / "files" / key for key in manifest["files"]["keys"]}
        try:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
                conn.execute(text(f'CREATE DATABASE "{name}"'))
        except SQLAlchemyError as exc:
            raise RestoreError(
                "no_createdb", "Restoring one learner needs permission to create a database (for a throwaway copy)."
            ) from exc
        try:
            backup._run(  # noqa: SLF001
                "pg_restore",
                [*tools.pg_restore, *tools.args(url, name), "--no-owner", "--exit-on-error"],
                env=tools.env(url),
                stdin=dump,
            )
        except backup.BackupError as exc:
            raise RestoreError(exc.code, exc.message) from exc
        _upgrade(url.set(database=name).render_as_string(hide_password=False))
        engine = create_engine(url.set(database=name))
        yield Opened(folder, snapshot_time(folder.name), engine, files, identity)
    finally:
        if engine is not None:
            engine.dispose()
        try:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        finally:
            admin.dispose()
            shutil.rmtree(work, ignore_errors=True)


def _upgrade(database_url: str) -> None:
    """An older backup: its copy gets the current structure (the same migrations an update runs)."""
    from alembic import command

    from ..cli import alembic_config

    config = alembic_config()
    config.attributes["database_url"] = database_url
    command.upgrade(config, "head")


# ---------------------------------------------------------------- what the backup holds for the request


def _user(db: Session, row: RestoreRequest) -> User:
    user = db.get(User, row.user_id)
    if user is None or user.deleted_at is not None:
        raise RestoreError("account_gone", "That account was deleted: nothing of it is ever restored.")
    return user


def courses_named(conn: Connection, user_id: uuid.UUID, name: str) -> list[dict[str, Any]]:
    """Courses of the learner in the backup whose title contains the name (as remembered), with what they hold."""
    c = Course.__table__
    rows = conn.execute(
        select(c.c.id, c.c.title, c.c.deleted_at)
        .where(c.c.user_id == user_id, func.lower(c.c.title).contains(" ".join(name.lower().split())))
        .order_by(c.c.title)
    ).all()
    out = []
    for course_id, title, deleted_at in rows:
        counts = _counts(conn, plan(c, c.c.id == course_id))
        out.append({"id": str(course_id), "title": title, "deleted": deleted_at is not None, **counts})
    return out


def _counts(conn: Connection, p: Plan) -> dict[str, int]:
    tables = Base.metadata.tables
    out = {}
    for table, label in COUNTED.items():
        if table in p.where:
            out[label] = int(conn.scalar(select(func.count()).select_from(tables[table]).where(p.condition(table))))
        else:
            out[label] = 0
    if "sources" in p.where:
        s = tables["sources"]
        out["bytes"] = int(conn.scalar(select(func.coalesce(func.sum(s.c.byte_size), 0)).where(p.condition("sources"))))
    return out


def find(row: RestoreRequest, key_text: str | None, root: Path | None = None) -> list[dict[str, Any]]:
    """Every kept backup, newest first, and what it holds for the request. Changes nothing."""
    out = []
    for folder in reversed(snapshots_in(root)):
        with opened(folder, key_text) as o, o.engine.connect() as conn:
            if row.scope == "course":
                found = courses_named(conn, row.user_id, row.course_name or "")
            else:
                found = [
                    {"title": "everything", **_counts(conn, plan(User.__table__, User.__table__.c.id == row.user_id))}
                ]
        out.append({"snapshot": folder.name, "taken_at": o.taken_at.isoformat(), "found": found})
    return out


# ---------------------------------------------------------------- bringing rows back


@dataclass
class Outcome:
    snapshot: str
    taken_at: datetime
    course_title: str | None = None
    restored: dict[str, int] = field(default_factory=dict)  # table -> rows
    skipped_on_purpose: int = 0  # removed with Delete now (without the operator's flag)
    skipped_deleted: int = 0  # already deleted when the backup was made
    skipped_missing_link: int = 0  # needs something that is neither here nor coming back
    skipped_conflict: int = 0  # clashes with something that exists now
    files_copied: int = 0
    files_bytes: int = 0
    files_unavailable: int = 0
    due_this_week: int = 0
    deleted_on_purpose_restored: int = 0
    listed: dict[str, list[uuid.UUID]] = field(default_factory=dict)  # brought back although on the list

    def counts(self) -> dict[str, int]:
        return {label: self.restored.get(table, 0) for table, label in COUNTED.items()}

    def result(self, tz: ZoneInfo) -> dict[str, Any]:
        day = self.taken_at.astimezone(tz)
        return {
            "snapshot": self.snapshot,
            "backup_date": f"{day.day} {day:%b %Y}",
            "course_title": self.course_title,
            **self.counts(),
            "rows": sum(self.restored.values()),
            "files_copied": self.files_copied,
            "due_this_week": self.due_this_week,
        }


def _pk(table: Table) -> list[Any]:
    return list(table.primary_key.columns)


def _key(table: Table, row: dict[str, Any]) -> tuple[Any, ...]:
    return tuple(row[c.name] for c in _pk(table))


def _excluded(conn: Connection, user_id: uuid.UUID, include_on_purpose: bool) -> tuple[set[tuple[str, Any]], int]:
    """Rows (table, key) the list keeps out: what the learner removed with Delete now (unless allowed), and what
    hangs on it. ``expired`` stays allowed: the learner asked."""
    out: set[tuple[str, Any]] = set()
    roots = 0
    tables = Base.metadata.tables
    for (table_name, row_id), entry in removed.current().items():
        if entry.reason == "expired" or (entry.reason == "delete_now" and include_on_purpose):
            continue
        if entry.user_id not in (None, user_id) or table_name not in tables:
            continue
        table = tables[table_name]
        if conn.scalar(select(func.count()).select_from(table).where(table.c.id == row_id)) == 0:
            continue
        roots += 1
        p = plan(table, table.c.id == row_id)
        for name in p.where:
            t = tables[name]
            for r in conn.execute(select(*_pk(t)).where(p.condition(name))):
                out.add((name, tuple(r)))
    return out, roots


def _exists_live(db: Session, table: Table, keys: list[tuple[Any, ...]]) -> set[tuple[Any, ...]]:
    if not keys:
        return set()
    cols = _pk(table)
    found: set[tuple[Any, ...]] = set()
    for i in range(0, len(keys), 500):
        chunk = keys[i : i + 500]
        cond = cols[0].in_([k[0] for k in chunk]) if len(cols) == 1 else tuple_(*cols).in_(chunk)
        found |= {tuple(r) for r in db.execute(select(*cols).where(cond))}
    return found


def _referenced_live(db: Session, column: Any, values: set[Any]) -> set[Any]:
    if not values:
        return set()
    out: set[Any] = set()
    vals = list(values)
    for i in range(0, len(vals), 500):
        out |= set(db.scalars(select(column).where(column.in_(vals[i : i + 500]))))
    return out


def restore(
    row_id: uuid.UUID,
    folder: Path,
    key_text: str | None,
    *,
    course_id: uuid.UUID | None = None,
    include_deleted_on_purpose: bool = False,
    apply: bool = False,
) -> Outcome:
    """Bring back what is missing (``apply``) or say exactly what that would do (dry run, rolled back)."""
    with new_session() as db:
        req = db.get(RestoreRequest, row_id)
        if req is None:
            raise RestoreError("not_found", "No such restore request.")
        if req.status not in ("sent", "in_progress"):
            raise RestoreError("closed", f"That request is {req.status.replace('_', ' ')}; nothing to do.")
        if include_deleted_on_purpose and not req.deleted_on_purpose:
            raise RestoreError(
                "not_asked",
                "The learner did not say they removed it themselves; --include-deleted-on-purpose is refused.",
            )
        user = _user(db, req)
        user_id, tz = user.id, ZoneInfo(user.timezone)
        scope, name = req.scope, req.course_name
    with opened(folder, key_text) as o:
        outcome = Outcome(folder.name, o.taken_at)
        with o.engine.connect() as conn, new_session() as db:
            user = db.get(User, user_id)
            assert user is not None
            c = Course.__table__
            root_deleted_at = None
            if scope == "course":
                if course_id is None:
                    found = courses_named(conn, user_id, name or "")
                    if len(found) != 1:
                        raise RestoreError(
                            "course_ambiguous" if found else "course_not_in_backup",
                            "More than one course matches; choose one with --course-id."
                            if found
                            else "This backup has no course of that name for the learner.",
                        )
                    course_id = uuid.UUID(found[0]["id"])
                course_row = conn.execute(select(c).where(c.c.id == course_id, c.c.user_id == user_id)).first()
                if course_row is None:
                    raise RestoreError("course_not_in_backup", "That course is not the learner's in this backup.")
                root_deleted_at = course_row._mapping["deleted_at"]
                p = plan(c, c.c.id == course_id)
            else:
                p = plan(User.__table__, User.__table__.c.id == user_id)
            keep_out, _ = _excluded(conn, user_id, include_deleted_on_purpose)
            listed = removed.current()
            _bring_back(db, conn, o, p, user, keep_out, listed, root_deleted_at, scope, outcome, apply)
            concept_ids = _recompute(db, user, outcome, course_id if scope == "course" else None)
            week = clock.now() + timedelta(days=7)
            if concept_ids:
                outcome.due_this_week = int(
                    db.scalar(
                        select(func.count())
                        .select_from(ReviewState)
                        .where(
                            ReviewState.user_id == user_id,
                            ReviewState.concept_id.in_(concept_ids),
                            ReviewState.due_at <= week,
                        )
                    )
                    or 0
                )
            if not apply:
                db.rollback()
                return outcome
            restore_requests.done(db, row_id, outcome.result(tz))
            db.commit()
        for table_name, ids in outcome.listed.items():
            removed.mark_restored(table_name, ids)
    return outcome


def _bring_back(
    db: Session,
    conn: Connection,
    o: Opened,
    p: Plan,
    user: User,
    keep_out: set[tuple[str, Any]],
    listed: dict[tuple[str, uuid.UUID], removed.Entry],
    root_deleted_at: datetime | None,
    scope: str,
    outcome: Outcome,
    apply: bool,
) -> None:
    brought: dict[str, set[tuple[Any, ...]]] = {}
    later: list[tuple[Table, dict[str, Any], dict[str, Any]]] = []  # self-references set after the whole table
    for table in Base.metadata.sorted_tables:
        if table.name not in p.where or table.name in SKIP:
            continue
        rows = [dict(r._mapping) for r in conn.execute(select(table).where(p.condition(table.name)))]
        if not rows:
            continue
        live = _exists_live(db, table, [_key(table, r) for r in rows])
        writable = [col.name for col in table.c if col.computed is None]
        refs = [(fk.parent, fk.column) for fk in table.foreign_keys]
        known: dict[str, set[Any]] = {}  # referenced column -> values that exist (live or brought back)
        for parent_col, ref_col in refs:
            values = {r[parent_col.name] for r in rows if r[parent_col.name] is not None}
            ref_table = ref_col.table
            have = _referenced_live(db, ref_col, values)
            if ref_col.name == "id" and len(_pk(ref_table)) == 1:
                have |= {k[0] for k in brought.get(ref_table.name, set())}
            known[f"{ref_table.name}.{ref_col.name}"] = have
        for r in rows:
            key = _key(table, r)
            if key in live:
                continue
            if (table.name, key) in keep_out:
                outcome.skipped_on_purpose += 1
                continue
            if "deleted_at" in table.c and r["deleted_at"] is not None:
                if root_deleted_at is not None and r["deleted_at"] == root_deleted_at:
                    r["deleted_at"] = None  # deleted together with the course asked for: it comes back with it
                else:
                    outcome.skipped_deleted += 1
                    continue
            if "user_id" in table.c and r["user_id"] not in (None, user.id):
                continue  # never another learner's row, whatever links to it
            values = {k: r[k] for k in writable}
            self_refs: dict[str, Any] = {}
            dropped = False
            for parent_col, ref_col in refs:
                v = values.get(parent_col.name)
                if v is None:
                    continue
                if ref_col.table is table:  # set once the whole table is in
                    self_refs[parent_col.name] = v
                    values[parent_col.name] = None if parent_col.nullable else v
                    continue
                if v in known[f"{ref_col.table.name}.{ref_col.name}"]:
                    continue
                if parent_col.nullable:
                    values[parent_col.name] = None
                else:
                    dropped = True
                    break
            if dropped:
                outcome.skipped_missing_link += 1
                continue
            if table.name == "courses":
                values["title"] = _free_title(db, user.id, values["title"])
                if scope == "course":
                    outcome.course_title = values["title"]
            try:
                with db.begin_nested():
                    db.execute(table.insert().values(**values))
            except IntegrityError:
                outcome.skipped_conflict += 1
                continue
            brought.setdefault(table.name, set()).add(key)
            outcome.restored[table.name] = outcome.restored.get(table.name, 0) + 1
            if self_refs:
                later.append((table, values, self_refs))
            if len(key) == 1 and (table.name, key[0]) in listed:
                outcome.listed.setdefault(table.name, []).append(key[0])
                if listed[(table.name, key[0])].reason == "delete_now":
                    outcome.deleted_on_purpose_restored += 1
        for t, values, self_refs in [x for x in later if x[0] is table]:
            have = {k[0] for k in brought.get(t.name, set())}
            have |= _referenced_live(db, t.c.id, set(self_refs.values()))
            fix = {col: v for col, v in self_refs.items() if v in have}
            if fix:
                db.execute(t.update().where(t.c.id == values["id"]).values(**fix))
    db.flush()
    _files(db, o, brought, outcome, apply)


def _free_title(db: Session, user_id: uuid.UUID, title: str) -> str:
    taken = set(db.scalars(select(Course.title).where(Course.user_id == user_id, Course.deleted_at.is_(None))))
    if title not in taken:
        return title
    candidate = f"{title} (restored)"
    n = 2
    while candidate in taken:
        candidate = f"{title} (restored {n})"
        n += 1
    return candidate


def _files(db: Session, o: Opened, brought: dict[str, set[tuple[Any, ...]]], outcome: Outcome, apply: bool) -> None:
    """Uploaded files the restored rows need and storage no longer has: copied from the backup, checked."""
    ids = [k[0] for k in brought.get("sources", set())]
    if not ids:
        return
    s = Base.metadata.tables["sources"]
    keys = {key: size for key, size in db.execute(select(s.c.storage_key, s.c.byte_size).where(s.c.id.in_(ids))) if key}
    for key, size in keys.items():
        try:
            dest = blob_path(key)
        except ValueError:
            outcome.files_unavailable += 1
            continue
        if dest.is_file():
            continue
        src = o.files.get(key)
        if src is None or not src.is_file():
            outcome.files_unavailable += 1
            continue
        outcome.files_copied += 1
        outcome.files_bytes += int(size or 0)
        if not apply:
            continue
        sha = key.rsplit("/", 1)[1]
        try:
            if o.identity is None:
                backup._copy_verified(src, dest, sha)  # noqa: SLF001
            else:
                backup._open_verified(src, dest, sha, o.identity)  # noqa: SLF001
        except backup.BackupError as exc:
            raise RestoreError(exc.code, exc.message) from exc


def _recompute(db: Session, user: User, outcome: Outcome, course_id: uuid.UUID | None) -> list[uuid.UUID]:
    """Review dates and fact schedules from what is there now (deterministic, no model)."""
    if not outcome.restored:
        return []
    q = select(Concept.id).where(Concept.user_id == user.id, Concept.deleted_at.is_(None))
    if course_id is not None:
        q = q.where(Concept.course_id == course_id)
    concept_ids = list(db.scalars(q.order_by(Concept.id)))
    if concept_ids:
        reviews.recompute(db, user, concept_ids, clock.now())
    fq = select(Fact).where(Fact.user_id == user.id, Fact.deleted_at.is_(None))
    if course_id is not None:
        fq = fq.where(Fact.course_id == course_id)
    for fact in db.scalars(fq):
        facts_svc.refresh(db, fact)
    db.flush()
    return concept_ids


def request_for(value: str) -> RestoreRequest:
    with new_session() as db:
        try:
            row = restore_requests.find(db, value)
        except ApiError as exc:
            raise RestoreError("not_found", exc.message) from exc
        db.expunge(row)
        return row
