"""Audio chapters of the learner's and suggested by an assistant (2026-12-02)

* ``audio_chapter_sets``: a whole list of chapters ``[{start, title}]`` for one audio file, either the learner's own
  (``learner``: accepted from a suggestion, or edited) or an assistant's suggestion (``suggested``), shown as
  suggested until the learner accepts it. A set is never changed in place: a new one replaces it and the old one is
  soft-deleted (``deleted_at``), so earlier chapters stay recoverable and audited. At most one live set of each
  origin per file.
* ``audio_positions.furthest_seconds``: the furthest point the learner reached in the file on any device, for
  "Check what stuck" (what you heard).

Downgrade: drops the table and the column (chapter titles the learner typed are lost; the audio and its file
chapters are not).

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-02 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audio_chapter_sets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sources.id"), nullable=False),
        sa.Column("origin", sa.String(12), nullable=False),
        sa.Column("chapters", postgresql.JSONB(), nullable=False),
        sa.Column("model_name", sa.String(120), nullable=True),
        sa.Column("accepted_from", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("origin IN ('learner','suggested')", name=op.f("ck_audio_chapter_sets_origin")),
        sa.CheckConstraint("jsonb_typeof(chapters) = 'array'", name=op.f("ck_audio_chapter_sets_chapters")),
    )
    op.create_index(op.f("ix_audio_chapter_sets_user_id"), "audio_chapter_sets", ["user_id"])
    op.create_index(op.f("ix_audio_chapter_sets_source_id"), "audio_chapter_sets", ["source_id"])
    op.create_index(
        "uq_audio_chapter_sets_live",
        "audio_chapter_sets",
        ["source_id", "origin"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.add_column(
        "audio_positions",
        sa.Column("furthest_seconds", sa.Float(), server_default="0", nullable=False),
    )
    op.execute("UPDATE audio_positions SET furthest_seconds = position_seconds")
    op.create_check_constraint(
        op.f("ck_audio_positions_furthest"),
        "audio_positions",
        "furthest_seconds >= 0 AND furthest_seconds <= 86400",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_audio_positions_furthest"), "audio_positions", type_="check")
    op.drop_column("audio_positions", "furthest_seconds")
    op.drop_index("uq_audio_chapter_sets_live", table_name="audio_chapter_sets")
    op.drop_index(op.f("ix_audio_chapter_sets_source_id"), table_name="audio_chapter_sets")
    op.drop_index(op.f("ix_audio_chapter_sets_user_id"), table_name="audio_chapter_sets")
    op.drop_table("audio_chapter_sets")
