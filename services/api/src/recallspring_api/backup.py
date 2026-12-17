"""Backups of the database and the uploaded files (docs/08 -> Backups). No model calls, no network.

Layout under ``backup_dir`` (other files there, e.g. hand-made ``*.dump`` files, are never touched)::

    snapshots/<YYYYMMDD-HHMMSS>/db.dump        pg_dump custom format, taken from one database snapshot (UTC name)
    snapshots/<YYYYMMDD-HHMMSS>/manifest.json  row counts per table, alembic version, files, check result
    files/<user>/<ab>/<sha256>                 uploaded originals, shared by all snapshots (content-addressed)
    status.json                                last attempt and last good backup, shown in Settings

With encryption on (a recovery key, 2026-11-27) a snapshot holds ``db.dump.age`` and ``secret.json.age`` (row counts
and which sealed file is which upload) instead of ``db.dump``, and uploads are ``sealed/<hmac>.age``: age (X25519)
to the public half of the learner's recovery key. The server never has the private half, so it can make backups
but not read them. The plain dump exists only in a temporary folder under ``run_dir`` while it is checked.

The row counts and the list of files are read in the same REPEATABLE READ transaction whose snapshot pg_dump uses
(``--snapshot``), so the check can compare exactly: the dump is restored into a throwaway database
``<db>_restore_check`` and every table must have the same number of rows. Files are copied once and checked
against their SHA-256 (their name). Old snapshots are thinned to the newest per day for ``backup_keep_daily`` days
and the newest per week for ``backup_keep_weekly`` calendar weeks (the newest snapshot always stays); files no kept
snapshot needs are removed.

Restoring never overwrites anything: ``restore`` creates a new database (and optionally fills an empty storage
folder); switching RecallSpring to it is a deliberate step by the owner (docs/08).
"""

from __future__ import annotations

import calendar
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pyrage
from pyrage import x25519
from sqlalchemy import create_engine, make_url, select, text
from sqlalchemy.engine import URL, Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from . import __version__, clock
from .config import get_settings

log = logging.getLogger(__name__)

LOCK_ID = 727_170_001  # pg advisory lock: one backup at a time per database
SNAPSHOT_RE = re.compile(r"^\d{8}-\d{6}$")
NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
KEY_RE = re.compile(r"^[0-9a-f-]{36}/[0-9a-f]{2}/[0-9a-f]{64}$")
SEALED_RE = re.compile(r"^[0-9a-f]{64}\.age$")
IDENTITY_RE = re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{40,80}")
DUMP_SEALED = "db.dump.age"
JOURNAL_COPY = Path("recovery") / "removed-for-good.jsonl"  # the deletion journal's copy (2026-12-17)
SECRET_MANIFEST = "secret.json.age"
CHECK_SUFFIX = "_restore_check"
STAMP = "%Y%m%d-%H%M%S"
RETRY_AFTER_FAILURE = timedelta(hours=1)
OVERDUE_AFTER = timedelta(days=1)  # past the scheduled time before Today says backups are missing
EVERY_MAX_DAYS = 90
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class BackupError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- paths and status


def server_root() -> Path:
    """The folder the server settings give (RS_BACKUP_DIR), else ``backups`` next to the uploads."""
    s = get_settings()
    return s.backup_dir if s.backup_dir is not None else s.storage_dir.parent / "backups"


def read_config() -> dict[str, Any]:
    """What was chosen in Settings (backup_settings_file). Unreadable means nothing was chosen."""
    try:
        data = json.loads(get_settings().backup_settings_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def folders_from_web() -> bool:
    """Whether Settings may choose folders on this computer (where backups go, the synced folder)."""
    s = get_settings()
    return bool(s.backup_settings_from_web and s.backup_folders_from_web)


def _chosen_dir() -> Path | None:
    if not folders_from_web():
        return None
    value = read_config().get("dir")
    return Path(value) if isinstance(value, str) and value and Path(value).is_absolute() else None


def backup_root() -> Path:
    """A folder chosen in Settings, else the server's (2026-11-27)."""
    return _chosen_dir() or server_root()


def location_source() -> str:
    if _chosen_dir() is not None:
        return "settings"
    return "server" if get_settings().backup_dir is not None else "default"


def _status_path() -> Path:
    return backup_root() / "status.json"


def read_status() -> dict[str, Any]:
    try:
        data = json.loads(_status_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) and value else None
    except ValueError:
        return None


def snapshots() -> list[Path]:
    """Complete snapshots, oldest first."""
    root = backup_root() / "snapshots"
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and SNAPSHOT_RE.match(p.name))


def _existing_ancestor(path: Path) -> Path:
    path = path.resolve()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _same_disk(a: Path, b: Path) -> bool:
    try:
        return os.stat(_existing_ancestor(a)).st_dev == os.stat(_existing_ancestor(b)).st_dev
    except OSError:
        return True


def status_view() -> dict[str, Any]:
    """What Settings shows. Never contains secrets (no database URL, no password)."""
    s = get_settings()
    st = read_status()
    kept = snapshots()
    disk = 0
    for sub in ("files", "sealed"):
        d = backup_root() / sub
        disk += sum(f.stat().st_size for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0
    disk += sum((p / n).stat().st_size for p in kept for n in ("db.dump", DUMP_SEALED) if (p / n).is_file())
    enc = encryption()
    plain = sum(1 for p in kept if not _manifest(p).get("encrypted"))
    last_success = _parse(st.get("last_success_at"))
    sch = schedule()
    next_due = None
    if s.backup_enabled:
        nxt = next_due_at(last_success, sch)
        next_due = nxt.isoformat() if nxt else "now"
    return {
        "enabled": s.backup_enabled,
        "location": str(backup_root()),
        "location_source": location_source(),
        "server_location": str(server_root()),
        "folder_from_web": folders_from_web(),
        "sync": sync_provider(backup_root()),
        "same_disk_as_storage": _same_disk(backup_root(), s.storage_dir),
        "schedule": sch,
        "schedule_label": schedule_label(sch),
        "timezone": zone().key,
        "keep_daily": s.backup_keep_daily,
        "keep_weekly": s.backup_keep_weekly,
        "keep_last": s.backup_keep_last,
        "keeps": "daily_weekly" if _is_daily(sch) else "last",
        "last_attempt_at": st.get("last_attempt_at"),
        "last_success_at": st.get("last_success_at"),
        "last_error": st.get("last_error") if _failed_last(st) else None,
        "last": st.get("last"),
        "next_due": next_due,
        "snapshots": [p.name for p in reversed(kept)],
        "disk_bytes": disk,
        "encryption": {"on": True, "key_id": enc["key_id"], "key_created_at": enc["key_created_at"]}
        if enc
        else {"on": False, "key_id": None, "key_created_at": None},
        "unencrypted_snapshots": plain,
        "folder_missing": folder_missing(),
        "remove_unencrypted_pending": bool(enc and read_config().get("remove_unencrypted")),
        "tools": tools_label(),
    }


# ---------------------------------------------------------------- is the backup disk there? (2026-12-17)
# A backup disk that is not mounted leaves an empty folder in its place. Each good backup leaves a marker in the
# backup folder and remembers it on the server (run_dir); when the folder is the same but the marker is gone,
# the disk is missing: no backup is written into the empty folder, Today and the phone alert say so at once.
FOLDER_MARKER = ".recallspring-backup-folder"
FOLDER_MISSING = (
    "The backup folder is empty or not the one RecallSpring used before: is the backup disk connected and "
    "mounted? No backup is made until it is back."
)


def _folder_memory() -> Path:
    return get_settings().run_dir / "backup-folder.json"


def _remember_folder(root: Path) -> None:
    marker = root / FOLDER_MARKER
    try:
        folder_id = json.loads(marker.read_text(encoding="utf-8"))["id"]
    except (OSError, ValueError, KeyError, TypeError):
        folder_id = str(uuid.uuid4())
        _write_json(marker, {"id": folder_id})
    _write_json(_folder_memory(), {"id": folder_id, "location": str(root)})


def folder_missing() -> bool:
    """True when the backup folder that held RecallSpring's backups no longer shows its marker."""
    try:
        memory = json.loads(_folder_memory().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False  # no good backup remembered yet
    root = backup_root()
    if not isinstance(memory, dict) or memory.get("location") != str(root):
        return False  # another folder was chosen on purpose; it is remembered after its first backup
    try:
        return json.loads((root / FOLDER_MARKER).read_text(encoding="utf-8")).get("id") != memory.get("id")
    except (OSError, ValueError, AttributeError):
        return True


def _failed_last(st: dict[str, Any]) -> bool:
    error = st.get("last_error")
    if not isinstance(error, dict):
        return False
    last_success, failed_at = _parse(st.get("last_success_at")), _parse(error.get("at"))
    return last_success is None or failed_at is None or failed_at >= last_success


def attention_item() -> dict[str, Any] | None:
    """A "Needs attention" entry when backups fail or are overdue (a day past the scheduled time)."""
    s = get_settings()
    if not s.backup_enabled:
        return None
    st = read_status()
    item: dict[str, Any] = {"kind": "backup", "id": None, "course_id": None}
    if folder_missing():
        return item | {"title": "The backup disk is not connected", "text": f"{FOLDER_MISSING} Settings → Backups."}
    if _failed_last(st):
        message = str(st["last_error"].get("message", "")).strip()
        return item | {
            "title": "The last backup failed",
            "text": f"{message} RecallSpring tries again within an hour; Settings → Backups has details.",
        }
    last_success = _parse(st.get("last_success_at"))
    if last_success is None:
        return item | {
            "title": "No backup yet",
            "text": "The first one runs by itself while RecallSpring runs, or use Back up now in Settings → Backups.",
        }
    now = clock.now()
    nxt = next_due_at(last_success)
    if nxt is not None and now > nxt + OVERDUE_AFTER:
        days = (now - last_success).days
        return item | {
            "title": f"No backup for {days} day{'s' if days != 1 else ''}",
            "text": "Backups run while the RecallSpring worker runs. Use Back up now in Settings → Backups.",
        }
    return None


# ---------------------------------------------------------------- PostgreSQL tools


@dataclass(frozen=True)
class PgTools:
    mode: str  # "bin" or "docker"
    pg_dump: list[str]
    pg_restore: list[str]

    def env(self, url: URL) -> dict[str, str]:
        """Connection details go in the environment, so the password is never on a command line. Inside the
        Docker container the local socket is used (no password)."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        if self.mode == "bin":
            env.update(
                PGHOST=url.host or "127.0.0.1",
                PGPORT=str(url.port or 5432),
                PGUSER=url.username or "",
                PGPASSWORD=url.password or "",
            )
        return env

    def args(self, url: URL, database: str) -> list[str]:
        if self.mode == "docker":
            return ["-U", url.username or "postgres", "-d", database]
        return ["-d", database]


def _exe(folder: Path, name: str) -> Path:
    return folder / (f"{name}.exe" if os.name == "nt" else name)


def find_tools() -> PgTools | None:
    """pg_dump/pg_restore from RS_BACKUP_PG_BIN, else PATH, else (development only) the dev database container.
    Production images ship the client tools; the Docker socket is never used there."""
    s = get_settings()
    if s.backup_pg_bin is not None:
        dump, restore = _exe(s.backup_pg_bin, "pg_dump"), _exe(s.backup_pg_bin, "pg_restore")
        return PgTools("bin", [str(dump)], [str(restore)]) if dump.is_file() and restore.is_file() else None
    dump_path, restore_path = shutil.which("pg_dump"), shutil.which("pg_restore")
    if dump_path and restore_path:
        return PgTools("bin", [dump_path], [restore_path])
    docker = shutil.which("docker")
    if docker and s.backup_docker_container and s.environment in ("development", "test"):
        c = s.backup_docker_container
        return PgTools("docker", [docker, "exec", "-i", c, "pg_dump"], [docker, "exec", "-i", c, "pg_restore"])
    return None


def tools_label() -> str | None:
    tools = find_tools()
    if tools is None:
        return None
    if tools.mode == "docker":
        return f"pg_dump in the Docker container {get_settings().backup_docker_container}"
    return f"pg_dump at {tools.pg_dump[0]}"


def _safe(message: str) -> str:
    password = make_url(get_settings().database_url).password
    if password:
        message = message.replace(password, "***")
    return message[:300]


def _run(
    label: str, cmd: list[str], *, env: dict[str, str], stdin: Path | None = None, stdout: Path | None = None
) -> None:
    timeout = get_settings().backup_timeout_seconds
    fin = open(stdin, "rb") if stdin else None  # noqa: SIM115
    fout = open(stdout, "wb") if stdout else None  # noqa: SIM115
    try:
        proc = subprocess.run(  # noqa: S603 - fixed tool paths; arguments are never shell-interpreted
            cmd,
            stdin=fin or subprocess.DEVNULL,
            stdout=fout or subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BackupError("timeout", f"{label} did not finish within {timeout} seconds.") from exc
    except OSError as exc:
        raise BackupError("tool_failed", f"Could not start {label}: {exc.strerror}.") from exc
    finally:
        for f in (fin, fout):
            if f:
                f.close()
    if proc.returncode != 0:
        lines = [ln for ln in proc.stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
        raise BackupError("tool_failed", _safe(f"{label} failed: {lines[-1].strip() if lines else 'no details'}"))


# ---------------------------------------------------------------- one backup


def _db_url() -> URL:
    return make_url(get_settings().database_url)


def _tables(conn: Connection) -> list[str]:
    rows = conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"))
    return [r[0] for r in rows if NAME_RE.match(r[0])]


def _counts(conn: Connection) -> dict[str, int]:
    return {t: int(conn.execute(text(f'SELECT count(*) FROM "{t}"')).scalar_one()) for t in _tables(conn)}


def _audit(actor_id: uuid.UUID | None, action: str, details: dict[str, Any], request_id: str | None) -> None:
    from .db import new_session
    from .services.events import audit

    try:
        with new_session() as db:
            audit(db, actor_id=actor_id, action=action, target_type="backup", details=details, request_id=request_id)
            db.commit()
    except SQLAlchemyError:
        log.warning("could not write the backup audit event", exc_info=True)


def run(
    reason: str = "scheduled", *, actor_id: uuid.UUID | None = None, request_id: str | None = None
) -> dict[str, Any]:
    """Make one backup now and return the new status view. Failures are recorded (status.json, audit) and raised
    as BackupError; "busy" (another backup is running) is neither recorded nor audited."""
    try:
        with _locked() as engine:
            return _run_locked(engine, reason, actor_id, request_id)
    except BackupError as exc:
        if exc.code == "database_unreachable":
            _record_failure(clock.now(), exc, reason, actor_id, request_id)
        raise


@contextmanager
def _locked() -> Iterator[Engine]:
    """One backup (or folder change) at a time: a PostgreSQL advisory lock held for the duration."""
    engine = create_engine(_db_url(), pool_pre_ping=True)
    try:
        try:
            lock_conn = engine.connect()
        except SQLAlchemyError as exc:
            raise BackupError("database_unreachable", "Could not connect to the database.") from exc
        with lock_conn:
            got = lock_conn.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": LOCK_ID}).scalar_one()
            lock_conn.commit()
            if not got:
                raise BackupError("busy", "Another backup is running right now; try again in a minute.")
            try:
                yield engine
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
                lock_conn.commit()
    finally:
        engine.dispose()


def _record_failure(
    started: datetime, error: BackupError, reason: str, actor_id: uuid.UUID | None, request_id: str | None
) -> None:
    status = read_status()
    status["last_attempt_at"] = started.isoformat()
    status["last_error"] = {"code": error.code, "message": error.message, "at": started.isoformat(), "reason": reason}
    try:
        if error.code != "backup_folder_missing":  # nothing is written into the empty folder of a missing disk
            _write_json(_status_path(), status)
    except OSError:
        log.warning("could not write the backup status", exc_info=True)
    _audit(actor_id, "backup.failed", {"code": error.code, "message": error.message, "reason": reason}, request_id)
    log.warning("backup failed (%s): %s", error.code, error.message)


def _free_name(started: datetime) -> str:
    root = backup_root() / "snapshots"
    name = started.strftime(STAMP)
    while (root / name).exists() or (root / f".partial-{name}").exists():
        started += timedelta(seconds=1)
        name = started.strftime(STAMP)
    return name


def _run_locked(engine: Engine, reason: str, actor_id: uuid.UUID | None, request_id: str | None) -> dict[str, Any]:
    from .services import removed as deletion_journal

    s = get_settings()
    root = backup_root()
    started = clock.now()
    partial: Path | None = None
    work: Path | None = None
    try:
        if folder_missing():
            raise BackupError("backup_folder_missing", FOLDER_MISSING)
        tools = find_tools()
        if tools is None:
            raise BackupError(
                "no_pg_dump",
                "pg_dump was not found (not on PATH and RS_BACKUP_PG_BIN is not set). Install the PostgreSQL client "
                "tools in the same major version as the database server.",
            )
        url = _db_url()
        enc = encryption()
        name = _free_name(started)
        partial = root / "snapshots" / f".partial-{name}"
        partial.mkdir(parents=True)
        # Encrypted: the plain dump never enters the backup folder (it may be synced); it waits in run_dir.
        if enc:
            work = Path(tempfile.mkdtemp(prefix="backup-", dir=_work_dir()))
        dump = (work or partial) / "db.dump"
        deletion_journal.start_backup_coverage(started)
        manifest = _dump(engine, tools, url, dump)
        keys = manifest.pop("_keys")
        counts = manifest["counts"]
        manifest.update(name=name, created_at=started.isoformat(), reason=reason, app_version=__version__)
        manifest["dump_bytes"] = dump.stat().st_size
        manifest["check"] = _check(tools, url, dump, counts) if s.backup_verify else {"method": "none"}
        if enc:
            manifest["files"], sealed = _seal_files(keys, root / "sealed", enc)
            _seal_snapshot(manifest, dump, partial, enc, sealed)
        else:
            manifest["files"] = _copy_files(keys, root / "files")
        _write_json(partial / "manifest.json", manifest)
        os.replace(partial, root / "snapshots" / name)
        partial = None
        try:  # the journal's copy with the backups (services/removed.py copy_to); never fails the backup
            journal_copied = deletion_journal.copy_to(root / JOURNAL_COPY)
        except OSError:
            log.warning("backup: could not copy the deletion journal next to the backups")
            journal_copied = False
        removed_plain = 0
        if enc and read_config().get("remove_unencrypted"):
            removed_plain = _remove_unencrypted(actor_id, request_id)
        removed = prune()
        files = manifest["files"]
        last = {
            "snapshot": name,
            "reason": reason,
            "encrypted": bool(enc),
            "tables": len(counts),
            "rows": sum(counts.values()),
            "files": files["count"],
            "files_copied": files["copied"],
            "files_missing": files["missing"],
            "files_bytes": files["bytes"],
            "dump_bytes": manifest["dump_bytes"],
            "check": manifest["check"]["method"],
            "removed_snapshots": removed + removed_plain,
            "journal_copied": journal_copied,
            "seconds": round((clock.now() - started).total_seconds(), 1),
        }
        status = read_status()
        status.update(last_attempt_at=started.isoformat(), last_success_at=started.isoformat(), last=last)
        _write_json(_status_path(), status)
        try:
            _remember_folder(root)
        except OSError:
            log.warning("backup: could not remember the backup folder")
        _audit(actor_id, "backup.created", last, request_id)
        log.info("backup %s done: %s rows, %s files, check %s", name, last["rows"], last["files"], last["check"])
        return status_view()
    except BackupError as exc:
        _record_failure(started, exc, reason, actor_id, request_id)
        raise
    except Exception as exc:  # unexpected: recorded without details that could hold secrets
        log.exception("backup failed unexpectedly")
        error = BackupError("unexpected", _safe(f"Unexpected error: {type(exc).__name__}."))
        _record_failure(started, error, reason, actor_id, request_id)
        raise error from exc
    finally:
        if partial is not None:
            shutil.rmtree(partial, ignore_errors=True)
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)


def _dump(engine: Engine, tools: PgTools, url: URL, target: Path) -> dict[str, Any]:
    """Row counts, file list and the dump, all from one database snapshot."""
    database = url.database or ""
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        snapshot_id = conn.execute(text("SELECT pg_export_snapshot()")).scalar_one()
        counts = _counts(conn)
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
        keys = sorted({r[0] for r in conn.execute(text("SELECT storage_key FROM sources"))})
        _run(
            "pg_dump",
            [*tools.pg_dump, *tools.args(url, database), "--format=custom", "--no-owner", f"--snapshot={snapshot_id}"],
            env=tools.env(url),
            stdout=target,
        )
        conn.rollback()
    return {"database": database, "alembic_version": version, "counts": counts, "_keys": keys}


def _copy_verified(src: Path, dest: Path, sha256: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")
    digest = hashlib.sha256()
    with open(src, "rb") as fin, open(tmp, "wb") as fout:
        while chunk := fin.read(1024 * 1024):
            digest.update(chunk)
            fout.write(chunk)
    if digest.hexdigest() != sha256:
        tmp.unlink(missing_ok=True)
        raise BackupError("file_corrupt", f"An uploaded file does not match its checksum ({sha256[:12]}…).")
    os.replace(tmp, dest)


def _copy_files(keys: list[str], files_dir: Path) -> dict[str, Any]:
    """Copy each original once (content-addressed). A file missing from storage but kept by an earlier backup
    stays listed; one missing everywhere is counted and reported."""
    storage = get_settings().storage_dir
    copied = missing = total = 0
    listed: list[str] = []
    for key in keys:
        if not KEY_RE.match(key):
            continue
        src, dest = storage / key, files_dir / key
        if dest.is_file() and (not src.is_file() or dest.stat().st_size == src.stat().st_size):
            listed.append(key)
            total += dest.stat().st_size
            continue
        if not src.is_file():
            missing += 1
            continue
        _copy_verified(src, dest, key.rsplit("/", 1)[1])
        listed.append(key)
        total += dest.stat().st_size
        copied += 1
    return {"count": len(listed), "copied": copied, "missing": missing, "bytes": total, "keys": listed}


def _open_verified(src: Path, dest: Path, sha256: str, identity: x25519.Identity) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")
    try:
        pyrage.decrypt_file(str(src), str(tmp), [identity])
    except pyrage.DecryptError as exc:
        tmp.unlink(missing_ok=True)
        raise BackupError("decrypt_failed", f"An uploaded file could not be decrypted ({sha256[:12]}…).") from exc
    if _sha256(tmp) != sha256:
        tmp.unlink(missing_ok=True)
        raise BackupError("file_corrupt", f"A restored file does not match its checksum ({sha256[:12]}…).")
    os.replace(tmp, dest)


def _admin_engine(url: URL) -> Engine:
    return create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")


def _check_name(database: str) -> str:
    name = f"{database}{CHECK_SUFFIX}"
    if not NAME_RE.match(name) or name == database or len(name) > 63:
        raise BackupError("invalid_name", "The database name cannot be used for a restore check.")
    return name


def _restored_counts(url: URL, database: str) -> dict[str, int]:
    engine = create_engine(url.set(database=database))
    try:
        with engine.connect() as conn:
            return _counts(conn)
    finally:
        engine.dispose()


def _check(tools: PgTools, url: URL, dump: Path, counts: dict[str, int]) -> dict[str, Any]:
    """Restore into a throwaway database and compare every table's row count. Without permission to create a
    database, the dump's table of contents is read instead (weaker, and reported as such)."""
    name = _check_name(url.database or "")
    admin = _admin_engine(url)
    try:
        try:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
                conn.execute(text(f'CREATE DATABASE "{name}"'))
        except SQLAlchemyError:  # e.g. no CREATEDB permission on a hosted database
            _run("pg_restore --list", [*tools.pg_restore, "--list"], env=tools.env(url), stdin=dump)
            return {"method": "listed", "note": "No permission to create a check database; the dump was only read."}
        try:
            _run(
                "pg_restore",
                [*tools.pg_restore, *tools.args(url, name), "--no-owner", "--exit-on-error"],
                env=tools.env(url),
                stdin=dump,
            )
            restored = _restored_counts(url, name)
        finally:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()
    different = sorted(t for t in counts if restored.get(t) != counts[t])
    if different:
        raise BackupError(
            "check_failed", f"The restored copy differs in {len(different)} table(s): {', '.join(different[:5])}."
        )
    return {"method": "restored", "tables": len(restored), "rows": sum(restored.values())}


# ---------------------------------------------------------------- encryption with a recovery key (2026-11-27)


def key_id(recipient: str) -> str:
    """A short name for a recovery key, shown in Settings and needed-key messages (not a secret)."""
    return hashlib.sha256(recipient.encode("ascii")).hexdigest()[:8].upper()


def encryption() -> dict[str, Any] | None:
    """The public half of the recovery key backups are locked with, or None while encryption is off."""
    config = read_config()
    recipient = config.get("recipient")
    if not isinstance(recipient, str) or not recipient.startswith("age1"):
        return None
    name_key = config.get("name_key")
    if not isinstance(name_key, str) or len(name_key) != 64:
        name_key = secrets.token_hex(32)
        config["name_key"] = name_key
        _write_json(get_settings().backup_settings_file, config)
    return {
        "recipient": recipient,
        "key_id": key_id(recipient),
        "key_created_at": config.get("key_created_at"),
        "name_key": name_key,
    }


def new_key() -> dict[str, str]:
    """A new recovery key. Only the caller sees the private half; nothing is stored until set_encryption."""
    identity = x25519.Identity.generate()
    recipient = str(identity.to_public())
    return {"identity": str(identity), "recipient": recipient, "key_id": key_id(recipient)}


def set_encryption(
    recipient: str,
    *,
    remove_unencrypted: bool = False,
    actor_id: uuid.UUID | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Lock the next backups with this public key. Older backups keep the key they were made with. Audited as
    ``backup.encryption_on`` or ``backup.key_replaced`` (key id only, never a key)."""
    s = get_settings()
    if not s.backup_settings_from_web:
        raise BackupError("folder_locked", "Backups are set in the server settings here.")
    recipient = recipient.strip()
    try:
        x25519.Recipient.from_str(recipient)
    except pyrage.RecipientError as exc:
        raise BackupError("invalid_key", "That is not the public half of a recovery key.") from exc
    with _locked():
        config = read_config()
        replacing = isinstance(config.get("recipient"), str)
        config.update(recipient=recipient, key_created_at=clock.now().isoformat())
        if not isinstance(config.get("name_key"), str):
            config["name_key"] = secrets.token_hex(32)
        if remove_unencrypted:
            config["remove_unencrypted"] = True
        _write_json(s.backup_settings_file, config)
    _audit(
        actor_id,
        "backup.key_replaced" if replacing else "backup.encryption_on",
        {"key_id": key_id(recipient), "remove_unencrypted": remove_unencrypted},
        request_id,
    )
    return status_view()


def _work_dir() -> Path:
    d = get_settings().run_dir / "backup-work"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest(folder: Path) -> dict[str, Any]:
    try:
        data = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _sealed_name(enc: dict[str, Any], key: str) -> str:
    """Random-looking and stable per key, so a file is sealed once and its name says nothing about the upload."""
    mac = hmac.new(bytes.fromhex(enc["name_key"]), f"{enc['key_id']}:{key}".encode(), hashlib.sha256)
    return f"{mac.hexdigest()}.age"


def _seal_files(keys: list[str], sealed_dir: Path, enc: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Encrypt each original once (checked against its SHA-256 first). Returns the plain manifest part (sealed
    names only) and the name -> storage key map that goes into the encrypted secret manifest."""
    storage = get_settings().storage_dir
    recipient = x25519.Recipient.from_str(enc["recipient"])
    copied = missing = total = 0
    mapping: dict[str, str] = {}
    for key in keys:
        if not KEY_RE.match(key):
            continue
        name = _sealed_name(enc, key)
        src, dest = storage / key, sealed_dir / name
        if not dest.is_file():
            if not src.is_file():
                missing += 1
                continue
            if _sha256(src) != key.rsplit("/", 1)[1]:
                raise BackupError("file_corrupt", f"An uploaded file does not match its checksum ({key[-64:][:12]}…).")
            sealed_dir.mkdir(parents=True, exist_ok=True)
            tmp = sealed_dir / f".{name}.tmp"
            pyrage.encrypt_file(str(src), str(tmp), [recipient])
            os.replace(tmp, dest)
            copied += 1
        mapping[name] = key
        total += dest.stat().st_size
    part = {"count": len(mapping), "copied": copied, "missing": missing, "bytes": total, "keys": []}
    return part | {"sealed": sorted(mapping)}, mapping


def _seal_snapshot(
    manifest: dict[str, Any], dump: Path, partial: Path, enc: dict[str, Any], sealed: dict[str, str]
) -> None:
    """Encrypt the checked dump into the snapshot and move what would reveal content (row counts per table, which
    file is which upload) into the encrypted secret manifest."""
    recipient = x25519.Recipient.from_str(enc["recipient"])
    tmp = partial / f".{DUMP_SEALED}.tmp"
    pyrage.encrypt_file(str(dump), str(tmp), [recipient])
    os.replace(tmp, partial / DUMP_SEALED)
    counts = manifest.pop("counts")
    secret = {"counts": counts, "files": sealed}
    (partial / SECRET_MANIFEST).write_bytes(pyrage.encrypt(json.dumps(secret).encode("utf-8"), [recipient]))
    manifest["totals"] = {"tables": len(counts), "rows": sum(counts.values())}
    manifest["encrypted"] = {"method": "age-x25519", "key_id": enc["key_id"], "recipient": enc["recipient"]}
    manifest["dump"] = {
        "file": DUMP_SEALED,
        "bytes": (partial / DUMP_SEALED).stat().st_size,
        "sha256": _sha256(partial / DUMP_SEALED),
    }


def _remove_unencrypted(actor_id: uuid.UUID | None, request_id: str | None) -> int:
    """After the first encrypted backup, when the learner asked for it: remove older snapshots that are not
    encrypted (their files go with the next prune). A snapshot whose manifest cannot be read is kept."""
    removed = 0
    for p in snapshots():
        m = _manifest(p)
        if m and not m.get("encrypted"):
            shutil.rmtree(p)
            removed += 1
    config = read_config()
    config.pop("remove_unencrypted", None)
    _write_json(get_settings().backup_settings_file, config)
    _audit(actor_id, "backup.unencrypted_removed", {"count": removed}, request_id)
    return removed


def _identity(key_file: Path | None, manifest: dict[str, Any]) -> x25519.Identity:
    enc = manifest["encrypted"]
    needed = f"key {enc.get('key_id')}"
    if key_file is None:
        raise BackupError("key_needed", f"This backup is encrypted: pass --key with your recovery key file ({needed}).")
    try:
        text_ = key_file.read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError as exc:
        raise BackupError("key_unreadable", f"Could not read the recovery key file {key_file}.") from exc
    return identity_from_text(text_, manifest)


def identity_from_text(text_: str, manifest: dict[str, Any]) -> x25519.Identity:
    """The recovery key in a text (a key file's content, or what was piped in on stdin), checked against the backup
    it must open. The text is never logged or kept."""
    enc = manifest["encrypted"]
    needed = f"key {enc.get('key_id')}"
    match = IDENTITY_RE.search(text_[:65536].upper())
    if not match:
        raise BackupError("key_unreadable", "No recovery key (AGE-SECRET-KEY-1…) found in that file.")
    try:
        identity = x25519.Identity.from_str(match.group(0))
    except pyrage.IdentityError as exc:
        raise BackupError("key_unreadable", "The recovery key in that file is damaged.") from exc
    if str(identity.to_public()) != enc.get("recipient"):
        raise BackupError("wrong_key", f"That recovery key does not open this backup; it needs {needed}.")
    return identity


# ---------------------------------------------------------------- choosing the folder (Settings, 2026-11-27)

GIB = 1024**3
# Folder names sync apps use; a hint only (only the sync app knows whether it really uploads).
_SYNC = (
    ("Dropbox", lambda part: part.startswith("dropbox")),
    ("OneDrive", lambda part: part.startswith("onedrive")),
    ("Google Drive", lambda part: part in ("google drive", "my drive") or part.startswith("googledrive")),
    ("iCloud Drive", lambda part: part in ("icloud drive", "iclouddrive", "com~apple~clouddocs")),
)
_POSIX_SYSTEM = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/proc", "/run", "/sbin", "/sys", "/usr")
_POSIX_TOP = {"/", "/home", "/mnt", "/media", "/opt", "/root", "/srv", "/tmp", "/var", "/Users", "/Volumes"}


def sync_provider(path: Path) -> str | None:
    parts = [x.lower() for x in path.parts]
    for name, match in _SYNC:
        if any(match(x) for x in parts):
            return name
    return None


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _system_refusal(p: Path) -> str | None:
    if os.name == "nt":
        if p == Path(p.anchor):
            return "Choose a folder, not a whole drive."
        windir = Path(os.environ.get("SystemRoot") or os.environ.get("WINDIR") or "C:\\Windows")
        system = [windir]
        names = ("ProgramFiles", "ProgramFiles(x86)", "ProgramData")
        system += [Path(os.environ[v]) for v in names if os.environ.get(v)]
        if any(_inside(p, x.resolve()) for x in system):
            return "That is a system folder; choose a folder of your own."
        return None
    posix = p.as_posix()
    if posix in _POSIX_TOP:
        return "Choose a folder of its own, not a top-level folder."
    if any(posix == x or posix.startswith(x + "/") for x in _POSIX_SYSTEM):
        return "That is a system folder; choose a folder of your own."
    return None


def _place_refusal(p: Path) -> str | None:
    s = get_settings()
    if refusal := _system_refusal(p):
        return refusal
    for other, what in ((s.storage_dir, "your uploaded files"), (s.secrets_dir, "the sign-in secrets")):
        o = other.resolve()
        if _inside(p, o) or _inside(o, p):
            return f"That folder holds or is inside {what}; backups need a folder of their own."
    return None


def _writable(folder: Path) -> bool:
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".recallspring-write-check-"):
            return True
    except OSError:
        return False


def check_folder(raw: str | None) -> dict[str, Any]:
    """Try a folder before it is saved: can RecallSpring write there, how much room is free, another disk than the
    uploads, and whether a sync app copies it elsewhere. Creates nothing (the write check leaves no file)."""
    checks: list[dict[str, str]] = []

    def add(check: str, level: str, message: str) -> None:
        checks.append({"id": check, "level": level, "text": message})

    def result(p: Path | None = None, **extra: Any) -> dict[str, Any]:
        return {
            "path": str(p) if p else None,
            "ok": all(c["level"] != "bad" for c in checks),
            "checks": checks,
            **extra,
        }

    value = (raw or "").strip().strip('"').strip()
    if not value:
        add("path", "bad", "Type the full path of a folder.")
        return result()
    if len(value) > 1000 or "\x00" in value:
        add("path", "bad", "That path is too long.")
        return result()
    given = Path(value).expanduser()
    if not given.is_absolute():
        add("path", "bad", "Use the full path, starting with a drive letter (D:\\…) or with /.")
        return result()
    p = given.resolve()
    if refusal := _place_refusal(p):
        add("place", "bad", refusal)
        return result(p)
    if p.exists() and not p.is_dir():
        add("place", "bad", "That is a file, not a folder.")
        return result(p)
    base = _existing_ancestor(p)
    if not base.is_dir() or not _writable(base):
        add("write", "bad", "RecallSpring cannot write there. Check the folder exists and may be written to.")
        return result(p)
    free = shutil.disk_usage(base).free
    needed = max(GIB, 2 * _folder_bytes(backup_root()))
    room = f"{free / GIB:,.0f} GB free" if free >= GIB else f"{free / 1024**2:,.0f} MB free"
    where = "RecallSpring can write here" if p.exists() else "RecallSpring can make this folder"
    tight = free < needed
    add("write", "warn" if tight else "ok", f"{where} · {room}" + (", which is tight" if tight else ""))
    same = _same_disk(p, get_settings().storage_dir)
    if same:
        add("disk", "warn", "Same disk as your uploads: a broken disk would take both")
    else:
        add("disk", "ok", "Another disk than your uploads, so a broken disk does not take both")
    provider = sync_provider(p)
    if provider:
        add("sync", "ok", f"Looks like a {provider} folder: copies leave this computer when {provider} syncs")
    if p == backup_root().resolve():
        add("current", "ok", "This is the folder backups go to now")
    return result(p, exists=p.exists(), free_bytes=free, same_disk=same, sync=provider)


def _folder_bytes(root: Path) -> int:
    total = 0
    for sub in ("files", "snapshots"):
        d = root / sub
        if d.is_dir():
            total += sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    return total


def set_folder(raw: str | None, *, actor_id: uuid.UUID | None = None, request_id: str | None = None) -> dict[str, Any]:
    """Save the folder chosen in Settings (None: back to the server's). Waits for no backup: refused while one runs.
    Backups already made stay where they are. Audited as ``backup.folder_changed``."""
    s = get_settings()
    if not folders_from_web():
        raise BackupError("folder_locked", "The backup folder is set in the server settings here (RS_BACKUP_DIR).")
    old = backup_root()
    with _locked():
        config = read_config()
        if raw is None:
            config.pop("dir", None)
            new = server_root()
        else:
            check = check_folder(raw)
            if not check["ok"]:
                bad = next(c["text"] for c in check["checks"] if c["level"] == "bad")
                raise BackupError("folder_refused", bad)
            new = Path(check["path"])
            new.mkdir(parents=True, exist_ok=True)
            config["dir"] = str(new)
        config["dir_changed_at"] = clock.now().isoformat()
        _write_json(s.backup_settings_file, config)
    _audit(
        actor_id,
        "backup.folder_changed",
        {"from": str(old), "to": str(new), "source": location_source(), "sync": sync_provider(new)},
        request_id,
    )
    return status_view()


# ---------------------------------------------------------------- retention


def retention_days() -> int | None:
    """How long something deleted can still be in a backup: the age of the oldest snapshot the retention keeps
    (ADR-016 §2, said in the delete dialogs). None when backups are off."""
    s = get_settings()
    if not s.backup_enabled:
        return None
    sch = schedule()
    if _is_daily(sch):
        return max(s.backup_keep_daily, s.backup_keep_weekly * 7)
    every = 31 if sch.get("every") == "monthly" else int(sch.get("days") or 1)
    return s.backup_keep_last * every


def keep_names(names: list[str], now: datetime) -> set[str]:
    """Daily backups: the newest snapshot of each of the last ``keep_daily`` days and of each ISO week of the last
    ``keep_weekly`` weeks by the calendar (2026-12-17: before, the newest weeks *that had one*, so after a
    gap an old week stayed longer than ``retention_days`` says). Less frequent ones: the last ``keep_last``
    (2026-11-27). The newest is always kept, however old: the last good backup is never thinned away."""
    s = get_settings()
    if not names:
        return set()
    if not _is_daily(schedule()):
        return set(sorted(names)[-s.backup_keep_last :])
    stamps = {n: datetime.strptime(n, STAMP) for n in names}
    keep = {max(names)}
    by_day: dict[Any, str] = {}
    by_week: dict[Any, str] = {}
    for n in sorted(names):  # later ones win: newest per day and per week
        by_day[stamps[n].date()] = n
        by_week[tuple(stamps[n].isocalendar())[:2]] = n
    today = now.replace(tzinfo=None).date()
    keep.update(n for day, n in by_day.items() if (today - day).days < s.backup_keep_daily)
    weeks = sorted(by_week, reverse=True)[: s.backup_keep_weekly]
    keep.update(by_week[w] for w in weeks if (today - stamps[by_week[w]].date()).days < s.backup_keep_weekly * 7)
    return keep


def prune() -> int:
    """Thin out old snapshots and remove files no kept snapshot needs. Only RecallSpring's own snapshot folders
    and content-addressed files are ever removed. Returns the number of snapshots removed."""
    root = backup_root()
    existing = snapshots()
    keep = keep_names([p.name for p in existing], clock.now())
    removed = 0
    for p in existing:
        if p.name not in keep:
            shutil.rmtree(p)
            removed += 1
    stale = clock.now().replace(tzinfo=None) - timedelta(days=1)
    snap_root = root / "snapshots"
    for p in snap_root.glob(".partial-*") if snap_root.is_dir() else []:
        stamp = p.name.removeprefix(".partial-")
        if SNAPSHOT_RE.match(stamp) and datetime.strptime(stamp, STAMP) < stale:
            shutil.rmtree(p, ignore_errors=True)
    needed: set[str] = set()
    sealed_needed: set[str] = set()
    for p in snapshots():
        try:
            files = json.loads((p / "manifest.json").read_text(encoding="utf-8"))["files"]
            needed.update(files["keys"])
            sealed_needed.update(files.get("sealed", []))
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("backup %s has no readable manifest; keeping every file", p.name)
            return removed
    files_dir = root / "files"
    if files_dir.is_dir():
        for f in files_dir.rglob("*"):
            if f.is_file() and KEY_RE.match(key := f.relative_to(files_dir).as_posix()) and key not in needed:
                f.unlink()
    sealed_dir = root / "sealed"
    if sealed_dir.is_dir():
        for f in sealed_dir.iterdir():
            if f.is_file() and SEALED_RE.match(f.name) and f.name not in sealed_needed:
                f.unlink()
    return removed


# ---------------------------------------------------------------- schedule


def schedule() -> dict[str, Any]:
    """How often backups run (2026-11-27): every ``days`` days, or monthly on ``day_of_month`` (the last day of a
    shorter month), at ``at`` in the first account's time zone. Chosen in Settings, else the server settings."""
    s = get_settings()
    out: dict[str, Any] = {"every": "days", "days": s.backup_every_days, "day_of_month": None, "at": s.backup_time}
    out["source"] = "server"
    chosen = read_config().get("schedule") if s.backup_settings_from_web else None
    if not isinstance(chosen, dict):
        return out
    days, dom, at = chosen.get("days"), chosen.get("day_of_month"), chosen.get("at")
    if chosen.get("every") == "monthly" and isinstance(dom, int) and 1 <= dom <= 31:
        out.update(every="monthly", days=None, day_of_month=dom)
    elif chosen.get("every") == "days" and isinstance(days, int) and 1 <= days <= EVERY_MAX_DAYS:
        out["days"] = days
    else:
        return out  # unreadable: the server's
    if isinstance(at, str) and TIME_RE.match(at):
        out["at"] = at
    out["source"] = "settings"
    return out


def _is_daily(sch: dict[str, Any]) -> bool:
    return sch["every"] == "days" and sch["days"] == 1


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def schedule_label(sch: dict[str, Any]) -> str:
    """For example "Daily at 03:00", "Every 2 weeks at 03:00", "Monthly on the 27th at 03:00"."""
    if sch["every"] == "monthly":
        return f"Monthly on the {_ordinal(sch['day_of_month'])} at {sch['at']}"
    days = sch["days"]
    named = {1: "Daily", 7: "Weekly", 14: "Every 2 weeks"}
    return f"{named.get(days, f'Every {days} days')} at {sch['at']}"


def zone() -> ZoneInfo:
    """The first account's time zone: a backup belongs to the whole installation. UTC before there is one."""
    from .db import new_session
    from .models import User

    try:
        with new_session() as db:
            name = db.scalar(select(User.timezone).order_by(User.created_at, User.id).limit(1))
        return ZoneInfo(name or "UTC")
    except (SQLAlchemyError, ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _month_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def next_due_at(last_success: datetime | None, sch: dict[str, Any] | None = None) -> datetime | None:
    """When the next scheduled backup is due; None: now (no good backup yet). Every N days: N days after the day of
    the last good one. Monthly: the first scheduled day after it. A backup missed while RecallSpring was off runs
    as soon as the worker runs again."""
    if last_success is None:
        return None
    sch = sch or schedule()
    tz = zone()
    hh, mm = (int(x) for x in sch["at"].split(":"))
    last = last_success.astimezone(tz).date()
    if sch["every"] == "monthly":
        day = _month_day(last.year, last.month, sch["day_of_month"])
        if day <= last:
            year, month = (last.year + 1, 1) if last.month == 12 else (last.year, last.month + 1)
            day = _month_day(year, month, sch["day_of_month"])
    else:
        day = last + timedelta(days=sch["days"])
    return datetime.combine(day, time(hh, mm), tzinfo=tz).astimezone(last_success.tzinfo)


def set_schedule(
    every: str,
    days: int | None,
    at: str,
    *,
    day_of_month: int | None = None,
    actor_id: uuid.UUID | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Choose how often backups run. Monthly without a day: today's day of the month. Audited as
    ``backup.schedule_changed`` with both labels."""
    s = get_settings()
    if not s.backup_settings_from_web:
        raise BackupError("folder_locked", "Backups are set in the server settings here.")
    if not TIME_RE.match(at):
        raise BackupError("invalid_schedule", "The time must be HH:MM, for example 03:00.")
    if every == "monthly":
        dom = day_of_month or clock.now().astimezone(zone()).day
        if not 1 <= dom <= 31:
            raise BackupError("invalid_schedule", "The day of the month must be 1 to 31.")
        chosen: dict[str, Any] = {"every": "monthly", "day_of_month": dom, "at": at}
    elif every == "days" and days is not None and 1 <= days <= EVERY_MAX_DAYS:
        chosen = {"every": "days", "days": days, "at": at}
    else:
        raise BackupError("invalid_schedule", f"Backups can run every 1 to {EVERY_MAX_DAYS} days, or monthly.")
    before = schedule_label(schedule())
    with _locked():
        config = read_config()
        config["schedule"] = chosen
        config["schedule_changed_at"] = clock.now().isoformat()
        _write_json(s.backup_settings_file, config)
    after = schedule_label(schedule())
    _audit(actor_id, "backup.schedule_changed", {"from": before, "to": after}, request_id)
    return status_view()


def due(now: datetime | None = None) -> bool:
    s = get_settings()
    if not s.backup_enabled:
        return False
    now = now or clock.now()
    st = read_status()
    nxt = next_due_at(_parse(st.get("last_success_at")))
    if nxt is not None and now < nxt:
        return False
    if _failed_last(st):
        failed_at = _parse(st["last_error"].get("at"))
        if failed_at and now - failed_at < RETRY_AFTER_FAILURE:
            return False
    return True


def run_if_due() -> bool:
    """Called by the worker. Never raises: a failure is recorded and retried after an hour."""
    if not due():
        return False
    try:
        run("scheduled")
    except BackupError:
        pass
    except Exception:  # noqa: BLE001 - the worker must keep processing jobs
        log.exception("scheduled backup crashed")
    return True


# ---------------------------------------------------------------- restore


def resolve(snapshot: str, root: Path | None = None) -> Path:
    root = root or backup_root()
    found = sorted(p for p in (root / "snapshots").glob("*") if p.is_dir() and SNAPSHOT_RE.match(p.name))
    if snapshot == "latest":
        if not found:
            raise BackupError("no_snapshot", f"There is no backup in {root} yet.")
        return found[-1]
    for p in found:
        if p.name == snapshot:
            return p
    raise BackupError("no_snapshot", f"No backup called {snapshot} in {root}.")


def restore(
    snapshot: str,
    database: str,
    storage: Path | None = None,
    *,
    key_file: Path | None = None,
    root: Path | None = None,
    removed_list: Path | None = None,
) -> dict[str, Any]:
    """Restore a snapshot into a NEW database (and optionally an empty storage folder). Never overwrites: refuses
    the database RecallSpring uses, any existing database and a non-empty folder. ``root`` reads backups from
    another folder (e.g. one used before the folder was changed); an encrypted backup needs ``key_file``."""
    from .services import removed

    if not NAME_RE.match(database) or len(database) > 63:
        raise BackupError("invalid_name", "Use a new database name of lowercase letters, digits and underscores.")
    url = _db_url()
    if database in (url.database, "postgres", "template0", "template1") or database.endswith(CHECK_SUFFIX):
        raise BackupError("would_overwrite", f"{database} cannot be used; choose a new name.")
    if storage is not None:
        if storage.resolve().is_relative_to(get_settings().storage_dir.resolve()):
            raise BackupError("would_overwrite", "That is the storage folder RecallSpring uses now; choose a new one.")
        if storage.exists() and (not storage.is_dir() or any(storage.iterdir())):
            raise BackupError("would_overwrite", f"{storage} is not an empty folder; choose an empty or new one.")
    tools = find_tools()
    if tools is None:
        raise BackupError("no_pg_dump", "pg_restore was not found (not on PATH and RS_BACKUP_PG_BIN is not set).")
    root = root or backup_root()
    folder = resolve(snapshot, root)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    identity = _identity(key_file, manifest) if manifest.get("encrypted") else None
    snapshot_at = _parse(manifest.get("created_at"))
    if snapshot_at is None:
        snapshot_at = datetime.strptime(folder.name, STAMP).replace(tzinfo=ZoneInfo("UTC"))
    # Refusals must leave existing databases alone, even when the journal has not been supplied.
    admin = _admin_engine(url)
    try:
        with admin.connect() as conn:
            exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": database}).first()
    finally:
        admin.dispose()
    if exists:
        raise BackupError("would_overwrite", f"{database} already exists; choose a new name.")
    entries, digest = removed.for_recovery(snapshot_at, removed_list)
    work = Path(tempfile.mkdtemp(prefix="restore-", dir=_work_dir())) if identity else None
    try:
        return _restore(
            folder, manifest, identity, work, root, url, tools, database, storage, entries, snapshot_at, digest
        )
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)


def _restore(
    folder: Path,
    manifest: dict[str, Any],
    identity: x25519.Identity | None,
    work: Path | None,
    root: Path,
    url: URL,
    tools: PgTools,
    database: str,
    storage: Path | None,
    entries: dict[tuple[str, uuid.UUID], Any],
    snapshot_at: datetime,
    digest: str,
) -> dict[str, Any]:
    from .services import recovery

    if identity is not None and work is not None:
        dump = work / "db.dump"
        try:
            pyrage.decrypt_file(str(folder / DUMP_SEALED), str(dump), [identity])
            secret = json.loads(pyrage.decrypt((folder / SECRET_MANIFEST).read_bytes(), [identity]))
        except (pyrage.DecryptError, OSError, ValueError) as exc:
            raise BackupError("decrypt_failed", "The backup could not be decrypted; it may be damaged.") from exc
        counts: dict[str, int] = secret["counts"]
        sources = [(root / "sealed" / name, key) for name, key in secret["files"].items()]
    else:
        dump = folder / "db.dump"
        counts = manifest["counts"]
        sources = [(root / "files" / key, key) for key in manifest["files"]["keys"]]
    admin = _admin_engine(url)
    created = False
    target = create_engine(url.set(database=database))
    stage: Path | None = None
    try:
        with admin.connect() as conn:
            if conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": database}).first():
                raise BackupError("would_overwrite", f"The database {database} already exists; choose a new name.")
            conn.execute(text(f'CREATE DATABASE "{database}"'))
            created = True
            recovery.mark(conn, database, recovery.PENDING)
        _run(
            "pg_restore",
            [*tools.pg_restore, *tools.args(url, database), "--no-owner", "--exit-on-error"],
            env=tools.env(url),
            stdin=dump,
        )
        restored = _restored_counts(url, database)
        different = sorted(t for t, n in counts.items() if restored.get(t) != n)
        if different:
            raise BackupError("check_failed", f"Restored row counts differ: {', '.join(different[:5])}.")
        keys, purged = recovery.prepare(target, entries)
        rows = sum(_restored_counts(url, database).values())
        files = 0
        if storage is not None:
            storage.parent.mkdir(parents=True, exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix=".recallspring-restore-", dir=storage.parent))
            for src, key in sources:
                if key not in keys or not (KEY_RE.fullmatch(key) and src.is_file()):
                    continue
                if identity is None:
                    _copy_verified(src, stage / key, key.rsplit("/", 1)[1])
                else:
                    _open_verified(src, stage / key, key.rsplit("/", 1)[1], identity)
                files += 1
            if files != len(keys):
                raise BackupError("backup_files_missing", "One or more retained uploads are missing from the backup.")
        with target.begin() as conn:
            recovery.ready(conn, database, snapshot_at, digest)
            if storage is not None and stage is not None:
                if storage.exists():
                    storage.rmdir()  # refuses a directory that became non-empty during recovery
                stage.rename(storage)
    except Exception:
        target.dispose()
        if created:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE "{database}" WITH (FORCE)'))
        raise
    finally:
        target.dispose()
        admin.dispose()
        if stage is not None and stage.exists():
            shutil.rmtree(stage)
    return {
        "snapshot": folder.name,
        "database": database,
        "database_url": url.set(database=database).render_as_string(hide_password=True),
        "rows": rows,
        "tables_differing": [],
        "files": files,
        "files_expected": len(keys),
        "purged_rows": purged,
        "encrypted": identity is not None,
        "storage": str(storage) if storage else None,
        "alembic_version": manifest.get("alembic_version"),
    }
