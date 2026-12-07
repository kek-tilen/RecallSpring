"""Deleting an account (ADR-016 §2, 2026-12-07)

* ``users.deleted_at``: the learner (or the operator) deleted the account. From that moment it cannot sign in and its
  sessions and connector tokens are ended; the worker removes everything of it at its next round (within 24 hours),
  the row itself last.

Downgrade: drops the column (an account still waiting to be removed would become usable again, so run the worker
first: it removes every waiting account within minutes).

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-07 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "deleted_at")
