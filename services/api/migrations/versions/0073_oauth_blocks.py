"""The operator blocks apps that sign in, and return addresses (OG6, 2026-12-10)

* ``oauth_clients.blocked_at``: a blocked app cannot start a sign-in or exchange a code or refresh token; its
  sign-ins are ended when it is blocked. Kept by the housekeeping while blocked.
* ``oauth_blocked_hosts``: return addresses (host names) no app may register or sign in with; their apps' sign-ins
  are ended when the host is blocked.

Downgrade: drops both. Every block is lost (apps and hosts can sign in again); sign-ins ended by a block stay ended.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-10 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0073"
down_revision: str | None = "0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("oauth_clients", sa.Column("blocked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "oauth_blocked_hosts",
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_oauth_blocked_hosts_created_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("host", name=op.f("pk_oauth_blocked_hosts")),
    )


def downgrade() -> None:
    op.drop_table("oauth_blocked_hosts")
    op.drop_column("oauth_clients", "blocked_at")
