"""Audio as material (2026-12-01)

* ``sources.kind`` allows ``audio`` (MP3, M4A, WAV, Ogg/Opus, FLAC, WebM audio), stored as uploaded and never decoded
  on the server.
* ``sources.duration_seconds``: the length the learner's browser read (0 < length <= 24 h), NULL until played.
* ``sources.transcript_source_id``: the subtitles or text file the learner chose as the audio's transcript.
* ``audio_positions``: where each learner stopped and the speed they listen at, one row per learner and file.

Downgrade: refused while any audio file exists (soft-deleted ones included), so no material is lost; otherwise the
table and columns are dropped and the old kind check is restored.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-01 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "kind IN ('pdf','markdown','text','image','docx','pptx','xlsx',"
    "'odt','odp','ods','csv','subtitles','notebook','code','latex')"
)
NEW_KINDS = (
    "kind IN ('pdf','markdown','text','image','docx','pptx','xlsx',"
    "'odt','odp','ods','csv','subtitles','notebook','code','latex','audio')"
)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_sources_kind"), "sources", type_="check")
    op.create_check_constraint(op.f("ck_sources_kind"), "sources", NEW_KINDS)
    op.add_column("sources", sa.Column("duration_seconds", sa.Float(), nullable=True))
    op.add_column(
        "sources",
        sa.Column("transcript_source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sources.id"), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_sources_duration"),
        "sources",
        "duration_seconds IS NULL OR (duration_seconds > 0 AND duration_seconds <= 86400)",
    )
    op.create_check_constraint(
        op.f("ck_sources_not_own_transcript"), "sources", "transcript_source_id IS NULL OR transcript_source_id <> id"
    )
    op.create_table(
        "audio_positions",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sources.id"), primary_key=True),
        sa.Column("position_seconds", sa.Float(), nullable=False),
        sa.Column("speed", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "position_seconds >= 0 AND position_seconds <= 86400", name=op.f("ck_audio_positions_position")
        ),
        sa.CheckConstraint("speed >= 0.5 AND speed <= 3", name=op.f("ck_audio_positions_speed")),
    )


def downgrade() -> None:
    audio = op.get_bind().scalar(sa.text("SELECT count(*) FROM sources WHERE kind = 'audio'"))
    if audio:
        raise RuntimeError(
            f"{audio} audio file(s) are stored; downgrading below 0054 would make them invalid. Keep 0054, or remove "
            "the audio files for good first."
        )
    op.drop_table("audio_positions")
    op.drop_constraint(op.f("ck_sources_not_own_transcript"), "sources", type_="check")
    op.drop_constraint(op.f("ck_sources_duration"), "sources", type_="check")
    op.drop_column("sources", "transcript_source_id")
    op.drop_column("sources", "duration_seconds")
    op.drop_constraint(op.f("ck_sources_kind"), "sources", type_="check")
    op.create_check_constraint(op.f("ck_sources_kind"), "sources", OLD_KINDS)
