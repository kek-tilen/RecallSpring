"""Tell a learner when somebody else could set or did set their password (ADR-016 §1, 2026-12-18).

* ``account_notices``: one row per sign-in link the operator made and per password reset on the server, until the
  learner closes it. History keeps the same events for good.

Revision ID: 0076
Revises: 0075
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_notices",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("link_id", sa.UUID(), nullable=True),
        sa.Column("checked", sa.String(24), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_account_notices_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["sign_in_links.id"], name=op.f("fk_account_notices_link_id_sign_in_links"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_notices")),
    )
    op.create_index(op.f("ix_account_notices_user_id"), "account_notices", ["user_id"])
    op.create_index(op.f("ix_account_notices_link_id"), "account_notices", ["link_id"])


def downgrade() -> None:
    op.drop_table("account_notices")
