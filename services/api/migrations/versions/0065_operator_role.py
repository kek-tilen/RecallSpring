"""The operator role and suspended accounts (ADR-016 §1, 2026-12-06)

* ``users.role``: ``learner`` or ``operator``. The operator manages what belongs to the whole server (backups, their
  cloud copy, the synced folder, transcriber nodes, invitations, accounts). The oldest account, which managed these
  until now, becomes the operator, so an existing install behaves as before.
* ``users.suspended_at``: set by the operator; a suspended account cannot sign in and its sessions and connector
  tokens are ended.

Downgrade: drops both columns (the oldest account is again the one that manages the server).

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-06 23:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0065"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(16), nullable=False, server_default="learner"))
    op.create_check_constraint(op.f("ck_users_role"), "users", "role IN ('learner','operator')")
    op.add_column("users", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE users SET role = 'operator' WHERE id = (SELECT id FROM users ORDER BY created_at, id LIMIT 1)"
    )


def downgrade() -> None:
    op.drop_column("users", "suspended_at")
    op.drop_constraint(op.f("ck_users_role"), "users", type_="check")
    op.drop_column("users", "role")
