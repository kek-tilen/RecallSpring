"""Changes an assistant proposes and only the learner confirms (2026-12-06)

* ``change_proposals``: an archive, move, delete, merge or restore that an assistant proposed. It keeps what each
  item was when proposed, so a click on the form (or on Today) checks it again and does nothing when anything
  changed. Only the learner's click does the change; it expires after 24 hours. ``result`` keeps what is needed to
  undo it.

Downgrade: drops the table (the changes themselves stay as they are, with their own audit).

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-06 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = (
    "kind IN ('archive_files','unarchive_files','move_files','archive_folder','unarchive_folder','archive_course',"
    "'unarchive_course','delete_course','restore_course','delete_exam','restore_exam','merge_exams',"
    "'delete_facts','restore_facts')"
)
STATES = "state IN ('waiting','done','declined','stale','expired','undone')"


def upgrade() -> None:
    op.create_table(
        "change_proposals",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("course_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("items", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("params", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("proposed_by", sa.String(160), nullable=False),
        sa.Column("state", sa.String(10), server_default="waiting", nullable=False),
        sa.Column("result", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(KINDS, name=op.f("ck_change_proposals_kind")),
        sa.CheckConstraint(STATES, name=op.f("ck_change_proposals_state")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_change_proposals_user_id_users")),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], name=op.f("fk_change_proposals_course_id_courses")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_change_proposals")),
    )
    op.create_index(op.f("ix_change_proposals_user_id"), "change_proposals", ["user_id"])
    op.create_index("ix_change_proposals_waiting", "change_proposals", ["user_id", "state", "expires_at"])


def downgrade() -> None:
    op.drop_index("ix_change_proposals_waiting", table_name="change_proposals")
    op.drop_index(op.f("ix_change_proposals_user_id"), table_name="change_proposals")
    op.drop_table("change_proposals")
