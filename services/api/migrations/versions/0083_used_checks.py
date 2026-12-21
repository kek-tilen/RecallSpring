"""Browser checks that were used (2026-12-21; services/browser_check.py).

Before a public form sends a message, the browser solves a task the server signed. A SHA-256 of the task's signature
is kept for an hour so that it works once and so that the server knows how busy the forms are. Nothing about the
sender is kept.

Rollback: the table goes; a task used just before could then be sent once more within its five minutes.

Revision ID: 0083
Revises: 0082
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0083"
down_revision = "0082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "used_checks",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("form", sa.String(24), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_used_checks")),
    )
    op.create_index(op.f("ix_used_checks_used_at"), "used_checks", ["used_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_used_checks_used_at"), table_name="used_checks")
    op.drop_table("used_checks")
