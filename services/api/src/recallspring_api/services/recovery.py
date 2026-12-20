"""Prepare and guard a whole-instance recovery before it can serve traffic."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

from alembic import command
from sqlalchemy import Connection, Engine, delete, literal, select, text, update
from sqlalchemy.orm import Session

from .. import backup, clock
from ..models import Base, Invitation, SecondStep, Source, Suspension, TranscriberNode, User
from . import purge, removed

PREFIX = "recallspring-recovery:"
PENDING = f"{PREFIX}pending"

# A snapshot cannot tell which of these credentials were revoked after it was taken.
RESET_TABLES = (
    "auth_sessions",
    "connector_tokens",
    "oauth_requests",
    "oauth_tokens",
    "oauth_grants",
    "sign_in_links",
    "mail_messages",  # nothing that waited before the backup is sent again
    "mail_codes",
    "sign_ups",
    "open_sign_up",  # closed: the operator may have closed it after the backup, and opens it again
    "server_messages",  # about a moment before the backup; the operator writes a new one
    "passkeys",
    "second_step_removals",  # one that was cancelled after the backup must not go on
    "idempotency_records",
)


def mark(conn: Connection, database: str, marker: str | None) -> None:
    # A database comment survives restarts but is not included in our dumps (pg_dump without --create).
    name = conn.dialect.identifier_preparer.quote_identifier(database)
    value = literal(marker).compile(dialect=conn.dialect, compile_kwargs={"literal_binds": True}) if marker else "NULL"
    conn.exec_driver_sql(f"COMMENT ON DATABASE {name} IS {value}")


def prepare(engine: Engine, entries: dict[tuple[str, uuid.UUID], removed.Entry]) -> tuple[set[str], int]:
    """Upgrade and sanitize the destination only. Return the blob keys still needed by that database."""
    from ..cli import alembic_config

    installed = Path("/app/api/alembic.ini")
    config = alembic_config(installed if installed.is_file() else None)
    config.attributes["database_url"] = engine.url.render_as_string(hide_password=False)
    command.upgrade(config, "head")

    purged = 0
    with Session(engine) as db, db.begin():
        accounts = set(db.scalars(select(User.id).where(User.deleted_at.is_not(None))))
        accounts.update(row_id for table, row_id in entries if table == User.__tablename__)
        for user_id in accounts:
            if db.get(User, user_id) is not None:
                count, _ = purge.purge_account(db, user_id)
                purged += count
        for table_name, row_id in entries:
            if table_name == User.__tablename__:
                continue
            table = Base.metadata.tables[table_name]
            if db.scalar(select(table.c.id).where(table.c.id == row_id)) is not None:
                count, _ = purge.execute(db, purge.plan(table, table.c.id == row_id))
                purged += count
        for name in RESET_TABLES:
            db.execute(delete(Base.metadata.tables[name]))
        # Two-step sign-in stays on: without passkeys, the app or a recovery code opens the account. Codes used after
        # the backup would work again, so the learner is asked to make new ones (services/second_step.py).
        db.execute(update(SecondStep).values(codes_restored=True))
        # A planned deletion may have been taken back after the backup: the operator plans it again.
        db.execute(update(Suspension).values(delete_at=None, reminded_at=None))
        now = clock.now()
        db.execute(
            update(Invitation)
            .where(Invitation.used_at.is_(None), Invitation.withdrawn_at.is_(None))
            .values(withdrawn_at=now)
        )
        db.execute(update(TranscriberNode).where(TranscriberNode.revoked_at.is_(None)).values(revoked_at=now))
        keys = set(db.scalars(select(Source.storage_key)))
    return keys, purged


def ready(conn: Connection, database: str, snapshot: datetime, digest: str) -> None:
    mark(conn, database, PREFIX + json.dumps({"snapshot": snapshot.isoformat(), "journal": digest}))


def activate(engine: Engine) -> None:
    """Fail closed if a restore is incomplete or deletions changed before the first start."""
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(727170002)"))
        row = conn.execute(
            text(
                "SELECT datname, shobj_description(oid, 'pg_database') "
                "FROM pg_database WHERE datname=current_database()"
            )
        ).one()
        database, marker = row
        if not marker or not marker.startswith(PREFIX):
            return
        if marker == PENDING:
            raise backup.BackupError(
                "restore_incomplete", "This database was not fully restored. Restore to a new target."
            )
        expected = json.loads(marker.removeprefix(PREFIX))
        _, digest = removed.for_recovery(datetime.fromisoformat(expected["snapshot"]))
        if digest != expected["journal"]:
            raise backup.BackupError(
                "removal_history_changed",
                "The deletion journal has changed. Restore again with the latest journal before switching.",
            )
        mark(conn, database, None)
