"""Fair turns in the job queue (ADR-016 §7, 2026-12-07)

* ``jobs.started_at``: when the job was last claimed by a worker. The next job goes to the learner whose last job
  started longest ago (ingest/jobs.py), so one learner's many uploads no longer hold up everyone else's.
* ``ix_jobs_user_started`` (user_id, started_at): finds a learner's last start without reading all their jobs.

Downgrade: drops the index and the column; the worker then takes jobs in the order they were queued, as before.

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-07 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_jobs_user_started", "jobs", ["user_id", "started_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_jobs_user_started", table_name="jobs")
    op.drop_column("jobs", "started_at")
