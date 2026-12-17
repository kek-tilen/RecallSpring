"""Keep requests for Cloud invitations until the operator handles them or they expire.

Revision ID: 0075
Revises: 0074
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "invitation_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invitation_requests")),
    )
    op.create_index("uq_invitation_requests_email_folded", "invitation_requests", [sa.text("lower(email)")], unique=True)


def downgrade() -> None:
    op.drop_table("invitation_requests")
