"""Cheat sheets (2026-11-28)

One printable cheat sheet per exam: ``cheat_sheets`` (the learner's options) and ``cheat_sheet_items`` (key points,
formulas and lines from the learner's notes, written by the assistant on request, each with its source; pinned,
hidden or edited by the learner). New tables only; no existing data changes.

Downgrade drops both tables, and with them every cheat sheet. Export the sheets first (Settings › Data › Export
includes them as Markdown) if they should be kept.

Revision ID: 0044
Revises: 0043
Create Date: 2026-11-28 20:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "cheat_sheets",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("target_id", UUID, nullable=False),
        sa.Column("options", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_cheat_sheets_user_id_users")),
        sa.ForeignKeyConstraint(
            ["target_id"], ["study_targets.id"], name=op.f("fk_cheat_sheets_target_id_study_targets")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cheat_sheets")),
        sa.UniqueConstraint("user_id", "target_id", name="uq_cheat_sheets_user_target"),
    )
    op.create_index(op.f("ix_cheat_sheets_user_id"), "cheat_sheets", ["user_id"])
    op.create_index(op.f("ix_cheat_sheets_target_id"), "cheat_sheets", ["target_id"])
    op.create_table(
        "cheat_sheet_items",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("sheet_id", UUID, nullable=False),
        sa.Column("concept_id", UUID, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("formula", sa.Text(), nullable=True),
        sa.Column("evidence_refs", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("note_id", UUID, nullable=True),
        sa.Column("note_revision", sa.Integer(), nullable=True),
        sa.Column("provider", sa.String(40), nullable=True),
        sa.Column("model", sa.String(120), nullable=True),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("pinned", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("hidden", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("edited_text", sa.Text(), nullable=True),
        sa.Column("copied_from_id", UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('point','formula','note')", name=op.f("ck_cheat_sheet_items_kind")),
        sa.CheckConstraint("(kind = 'note') = (note_id IS NOT NULL)", name=op.f("ck_cheat_sheet_items_note_source")),
        sa.CheckConstraint(
            "kind <> 'formula' OR formula IS NOT NULL", name=op.f("ck_cheat_sheet_items_formula_present")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_cheat_sheet_items_user_id_users")),
        sa.ForeignKeyConstraint(
            ["sheet_id"], ["cheat_sheets.id"], name=op.f("fk_cheat_sheet_items_sheet_id_cheat_sheets")
        ),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.id"], name=op.f("fk_cheat_sheet_items_concept_id_concepts")),
        sa.ForeignKeyConstraint(["note_id"], ["notes.id"], name=op.f("fk_cheat_sheet_items_note_id_notes")),
        sa.ForeignKeyConstraint(
            ["copied_from_id"],
            ["cheat_sheet_items.id"],
            name=op.f("fk_cheat_sheet_items_copied_from_id_cheat_sheet_items"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cheat_sheet_items")),
    )
    op.create_index(op.f("ix_cheat_sheet_items_user_id"), "cheat_sheet_items", ["user_id"])
    op.create_index(op.f("ix_cheat_sheet_items_sheet_id"), "cheat_sheet_items", ["sheet_id"])
    op.create_index("ix_cheat_sheet_items_sheet_live", "cheat_sheet_items", ["sheet_id", "deleted_at"])


def downgrade() -> None:
    op.drop_index("ix_cheat_sheet_items_sheet_live", table_name="cheat_sheet_items")
    op.drop_index(op.f("ix_cheat_sheet_items_sheet_id"), table_name="cheat_sheet_items")
    op.drop_index(op.f("ix_cheat_sheet_items_user_id"), table_name="cheat_sheet_items")
    op.drop_table("cheat_sheet_items")
    op.drop_index(op.f("ix_cheat_sheets_target_id"), table_name="cheat_sheets")
    op.drop_index(op.f("ix_cheat_sheets_user_id"), table_name="cheat_sheets")
    op.drop_table("cheat_sheets")
