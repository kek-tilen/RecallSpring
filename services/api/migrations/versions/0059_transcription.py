"""Transcription by the server's own transcriber (2026-12-04)

* ``transcriber_nodes``: machines of the server's owner that ask for work over HTTPS with their own token (only its
  hash is stored).
* ``transcriptions``: one per recording being transcribed; at most one open per recording.
* ``transcription_pieces``: a few minutes each, cut at silence with a little overlap; leased by a node, then done.
* ``sources.origin`` gains ``transcribed`` for the transcript it makes.

Downgrade: refused while a transcript made this way exists (it would lose where it came from); otherwise drops the
three tables and the origin.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-04 20:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORIGINS_OLD = "origin IN ('upload','paste','import','web')"
ORIGINS_NEW = "origin IN ('upload','paste','import','web','transcribed')"


def _times() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "transcriber_nodes",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("token_hint", sa.String(12), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("model", sa.String(60), nullable=True),
        sa.Column("device", sa.String(20), nullable=True),
        sa.Column("speed", sa.Float(), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        *_times(),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name=op.f("fk_transcriber_nodes_created_by_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transcriber_nodes")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_transcriber_nodes_token_hash")),
    )
    op.create_table(
        "transcriptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcript_source_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("language", sa.String(12), nullable=True),
        sa.Column("status", sa.String(20), server_default="preparing", nullable=False),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column("error", sa.String(60), nullable=True),
        sa.Column("models", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        *_times(),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('preparing','queued','running','done','stopped','failed')",
            name=op.f("ck_transcriptions_status"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_transcriptions_user_id_users")),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], name=op.f("fk_transcriptions_source_id_sources")),
        sa.ForeignKeyConstraint(
            ["transcript_source_id"], ["sources.id"], name=op.f("fk_transcriptions_transcript_source_id_sources")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transcriptions")),
    )
    op.create_index(op.f("ix_transcriptions_user_id"), "transcriptions", ["user_id"])
    op.create_index(op.f("ix_transcriptions_source_id"), "transcriptions", ["source_id"])
    op.create_index(
        "uq_transcriptions_open_source",
        "transcriptions",
        ["source_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('preparing','queued','running')"),
    )
    op.create_table(
        "transcription_pieces",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("transcription_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("start", sa.Float(), nullable=False),
        sa.Column("end", sa.Float(), nullable=False),
        sa.Column("keep_from", sa.Float(), nullable=False),
        sa.Column("keep_to", sa.Float(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("status", sa.String(20), server_default="queued", nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=True),
        sa.Column("node_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(60), nullable=True),
        sa.Column("segments", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("language", sa.String(12), nullable=True),
        sa.Column("model", sa.String(60), nullable=True),
        *_times(),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','leased','done','failed','dropped')", name=op.f("ck_transcription_pieces_status")
        ),
        sa.CheckConstraint(
            'start >= 0 AND "end" > start AND keep_to > keep_from', name=op.f("ck_transcription_pieces_times")
        ),
        sa.ForeignKeyConstraint(
            ["transcription_id"],
            ["transcriptions.id"],
            name=op.f("fk_transcription_pieces_transcription_id_transcriptions"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_transcription_pieces_user_id_users")),
        sa.ForeignKeyConstraint(
            ["node_id"], ["transcriber_nodes.id"], name=op.f("fk_transcription_pieces_node_id_transcriber_nodes")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transcription_pieces")),
        sa.UniqueConstraint("transcription_id", "seq", name="uq_transcription_pieces_seq"),
    )
    op.create_index(op.f("ix_transcription_pieces_transcription_id"), "transcription_pieces", ["transcription_id"])
    op.create_index(op.f("ix_transcription_pieces_user_id"), "transcription_pieces", ["user_id"])
    op.create_index("ix_transcription_pieces_queue", "transcription_pieces", ["status", "day"])
    op.drop_constraint(op.f("ck_sources_origin"), "sources", type_="check")
    op.create_check_constraint(op.f("ck_sources_origin"), "sources", ORIGINS_NEW)


def downgrade() -> None:
    made = op.get_bind().execute(sa.text("SELECT count(*) FROM sources WHERE origin = 'transcribed'")).scalar()
    if made:
        raise RuntimeError(
            f"{made} transcripts were made by RecallSpring's transcriber; downgrading would lose where they came from."
        )
    op.drop_constraint(op.f("ck_sources_origin"), "sources", type_="check")
    op.create_check_constraint(op.f("ck_sources_origin"), "sources", ORIGINS_OLD)
    op.drop_table("transcription_pieces")
    op.drop_table("transcriptions")
    op.drop_table("transcriber_nodes")
