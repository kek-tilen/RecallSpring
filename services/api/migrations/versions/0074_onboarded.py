"""First steps seen (onboarding, 2026-12-10)

* ``users.onboarded_at``: when the account finished or skipped the first steps (/welcome: connect an assistant, how
  RecallSpring works, how you study). Empty = the web app opens the first steps after sign-in. Every account that
  exists at this migration is marked as done, so nobody is interrupted.

Downgrade: drops the column. The web app then no longer opens the first steps by itself (Guide still links them).

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-10 15:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0074"
down_revision: str | None = "0073"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("onboarded_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE users SET onboarded_at = created_at")


def downgrade() -> None:
    op.drop_column("users", "onboarded_at")
