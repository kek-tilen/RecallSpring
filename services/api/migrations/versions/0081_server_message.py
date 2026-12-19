"""A message from the operator to everybody on the server (2026-12-19), and who closed it.

Rollback: the message that is shown is lost, nothing else.

Revision ID: 0081
Revises: 0080
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "server_messages",
        sa.Column("id", UUID, nullable=False),
        sa.Column("single", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("shown_until", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("single", name=op.f("ck_server_messages_single")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_messages")),
        sa.UniqueConstraint("single", name=op.f("uq_server_messages_single")),
    )
    op.create_table(
        "server_message_closes",
        sa.Column("id", UUID, nullable=False),
        sa.Column("message_id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["server_messages.id"],
            name=op.f("fk_server_message_closes_message_id_server_messages"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_server_message_closes_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_message_closes")),
        sa.UniqueConstraint("message_id", "user_id", name=op.f("uq_server_message_closes_message_id")),
    )
    op.create_index(op.f("ix_server_message_closes_user_id"), "server_message_closes", ["user_id"])


def downgrade() -> None:
    op.drop_table("server_message_closes")
    op.drop_table("server_messages")
