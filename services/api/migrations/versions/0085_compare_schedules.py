"""The learner's choice whether FSRS-6 is computed beside the review ladder (2026-12-31, ADR-014 §5).

NULL = not chosen: off on RecallSpring Cloud, on elsewhere. The worker removes the rows of accounts without it.

Revision ID: 0085
Revises: 0084
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0085"
down_revision: str | None = "0084"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("compare_schedules", sa.Boolean(), nullable=True))


def downgrade() -> None:
    # Rows removed meanwhile are derived: `recallspring recompute-reviews` makes them again.
    op.drop_column("users", "compare_schedules")
