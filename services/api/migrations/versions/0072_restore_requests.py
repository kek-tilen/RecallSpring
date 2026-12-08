"""Restore requests: a learner asks the operator to bring something back from a backup (2026-12-08)

* ``restore_requests``: one course (by the name the learner remembers) or everything missing, the learner's note,
  whether they removed it themselves with *Delete now*, the state (sent, in progress, done, not possible,
  withdrawn), the operator's note and what the restore did. At most one open request per learner.

The removed-for-good list (``RS_REMOVED_LIST_FILE``) is a file beside the database, not a table: it must survive a
restore of the database.

Downgrade: drops the table. Open requests are lost (learners can ask again); nothing restored is touched.

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-08 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0072"
down_revision: str | None = "0071"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "restore_requests",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("scope", sa.String(12), nullable=False),
        sa.Column("course_name", sa.String(200), nullable=True),
        sa.Column("when_text", sa.String(100), nullable=True),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("deleted_on_purpose", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("status", sa.String(12), server_default="sent", nullable=False),
        sa.Column("operator_note", sa.String(500), nullable=True),
        sa.Column("result", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("scope IN ('course','everything')", name=op.f("ck_restore_requests_scope")),
        sa.CheckConstraint(
            "status IN ('sent','in_progress','done','not_possible','withdrawn')",
            name=op.f("ck_restore_requests_status"),
        ),
        sa.CheckConstraint(
            "scope = 'everything' OR course_name IS NOT NULL", name=op.f("ck_restore_requests_course_named")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_restore_requests_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restore_requests")),
    )
    op.create_index(op.f("ix_restore_requests_user_id"), "restore_requests", ["user_id"])
    op.create_index(
        "uq_restore_requests_one_open",
        "restore_requests",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('sent','in_progress')"),
    )


def downgrade() -> None:
    op.drop_index("uq_restore_requests_one_open", table_name="restore_requests")
    op.drop_index(op.f("ix_restore_requests_user_id"), table_name="restore_requests")
    op.drop_table("restore_requests")
