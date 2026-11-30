"""The Focus timer in sync across the learner's devices (2026-11-30)

* ``focus_timers``: one row per learner with the timer's current state (phase, running or paused, when it ends, the
  block's ID, course, the four lengths and auto-start) and a change number (``revision``). Devices send the change
  number they last saw; an older one is refused, so the first change wins. Times are the server's epoch
  milliseconds. Finished blocks are still saved in ``focus_sessions`` as before.

Downgrade drops the table: each browser keeps its own copy of the timer, as before this change.

Revision ID: 0052
Revises: 0051
Create Date: 2026-11-30 21:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "focus_timers",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("state", postgresql.JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_focus_timers_revision")),
    )


def downgrade() -> None:
    op.drop_table("focus_timers")
