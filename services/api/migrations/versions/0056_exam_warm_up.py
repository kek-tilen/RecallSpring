"""Exam-day warm-up (2026-12-02)

* ``review_runs.kind``: ``review`` (Review now, as before) or ``warm_up`` (a few short questions on the day of an
  exam). ``review_runs.target_id`` names the exam of a warm-up. The one-open-run-per-course rule is now per kind,
  so a warm-up never takes the place of an open review.
* ``review_run_items.self_check``: the learner's own view after seeing a warm-up question's key points
  (``got_it``, ``partly``, ``missed``). Never a grade.

Downgrade: refused while a warm-up run exists (it would turn into a review run); otherwise the columns are dropped and
the old index is restored.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-02 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("review_runs", sa.Column("kind", sa.String(10), server_default="review", nullable=False))
    op.add_column(
        "review_runs",
        sa.Column("target_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("study_targets.id"), nullable=True),
    )
    op.create_check_constraint(op.f("ck_review_runs_kind"), "review_runs", "kind IN ('review','warm_up')")
    op.create_check_constraint(
        op.f("ck_review_runs_warm_up_target"), "review_runs", "(kind = 'warm_up') = (target_id IS NOT NULL)"
    )
    op.drop_index("uq_review_runs_open_course", table_name="review_runs")
    op.create_index(
        "uq_review_runs_open_course",
        "review_runs",
        ["user_id", "course_id", "kind"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.add_column("review_run_items", sa.Column("self_check", sa.String(8), nullable=True))
    op.create_check_constraint(
        op.f("ck_review_run_items_self_check"),
        "review_run_items",
        "self_check IS NULL OR self_check IN ('got_it','partly','missed')",
    )


def downgrade() -> None:
    warm = op.get_bind().scalar(sa.text("SELECT count(*) FROM review_runs WHERE kind = 'warm_up'"))
    if warm:
        raise RuntimeError(
            f"{warm} warm-up run(s) are stored; downgrading below 0056 would turn them into reviews. Keep 0056."
        )
    op.drop_constraint(op.f("ck_review_run_items_self_check"), "review_run_items", type_="check")
    op.drop_column("review_run_items", "self_check")
    op.drop_index("uq_review_runs_open_course", table_name="review_runs")
    op.create_index(
        "uq_review_runs_open_course",
        "review_runs",
        ["user_id", "course_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.drop_constraint(op.f("ck_review_runs_warm_up_target"), "review_runs", type_="check")
    op.drop_constraint(op.f("ck_review_runs_kind"), "review_runs", type_="check")
    op.drop_column("review_runs", "target_id")
    op.drop_column("review_runs", "kind")
