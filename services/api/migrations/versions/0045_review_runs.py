"""Review now: a kept run, a note for the assistant, Change answer (2026-11-28)

* ``review_runs`` and ``review_run_items``: the questions of one Review now run through a course's due concepts and
  the answer in force for each, so the learner can leave and continue where they stopped. At most one open run per
  course (partial unique index).
* ``attempts.learner_note``: an optional note for the assistant saved with an answer (at most 1000 characters).
* ``attempts.replaced_by_id`` and the status ``replaced``: Change answer while the answer still waits for a grade
  keeps the earlier text and marks it replaced; a replaced answer is never graded.

No existing row changes on upgrade.

Downgrade drops both tables (every kept run), the note and the link. Replaced answers become ``not_applicable`` so
the older app never offers them for grading. Export first (Settings › Data › Export) to keep the notes.

Revision ID: 0045
Revises: 0044
Create Date: 2026-11-28 23:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
OLD_STATUS = "status IN ('saved_awaiting_evaluation','evaluating','evaluated','not_applicable')"
NEW_STATUS = "status IN ('saved_awaiting_evaluation','evaluating','evaluated','not_applicable','replaced')"


def upgrade() -> None:
    op.add_column("attempts", sa.Column("learner_note", sa.Text(), nullable=True))
    op.add_column("attempts", sa.Column("replaced_by_id", UUID, nullable=True))
    op.create_foreign_key(
        op.f("fk_attempts_replaced_by_id_attempts"), "attempts", "attempts", ["replaced_by_id"], ["id"]
    )
    op.create_check_constraint(
        op.f("ck_attempts_learner_note"), "attempts", "learner_note IS NULL OR char_length(learner_note) <= 1000"
    )
    op.drop_constraint(op.f("ck_attempts_status"), "attempts", type_="check")
    op.create_check_constraint(op.f("ck_attempts_status"), "attempts", NEW_STATUS)

    op.create_table(
        "review_runs",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("course_id", UUID, nullable=False),
        sa.Column("without_question", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_reason", sa.String(10), nullable=True),
        sa.CheckConstraint(
            "end_reason IS NULL OR end_reason IN ('finished','ended','expired')", name=op.f("ck_review_runs_end_reason")
        ),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name=op.f("ck_review_runs_ended")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_review_runs_user_id_users")),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], name=op.f("fk_review_runs_course_id_courses")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_runs")),
    )
    op.create_index(op.f("ix_review_runs_user_id"), "review_runs", ["user_id"])
    op.create_index(op.f("ix_review_runs_course_id"), "review_runs", ["course_id"])
    op.create_index(
        "uq_review_runs_open_course",
        "review_runs",
        ["user_id", "course_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "review_run_items",
        sa.Column("run_id", UUID, nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("concept_id", UUID, nullable=False),
        sa.Column("question_id", UUID, nullable=False),
        sa.Column("attempt_id", UUID, nullable=True),
        sa.CheckConstraint("position BETWEEN 0 AND 499", name=op.f("ck_review_run_items_position")),
        sa.ForeignKeyConstraint(["run_id"], ["review_runs.id"], name=op.f("fk_review_run_items_run_id_review_runs")),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.id"], name=op.f("fk_review_run_items_concept_id_concepts")),
        sa.ForeignKeyConstraint(
            ["question_id"], ["questions.id"], name=op.f("fk_review_run_items_question_id_questions")
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["attempts.id"], name=op.f("fk_review_run_items_attempt_id_attempts")),
        sa.PrimaryKeyConstraint("run_id", "position", name=op.f("pk_review_run_items")),
    )


def downgrade() -> None:
    op.drop_table("review_run_items")
    op.drop_index("uq_review_runs_open_course", table_name="review_runs")
    op.drop_index(op.f("ix_review_runs_course_id"), table_name="review_runs")
    op.drop_index(op.f("ix_review_runs_user_id"), table_name="review_runs")
    op.drop_table("review_runs")
    op.execute("UPDATE attempts SET status = 'not_applicable' WHERE status = 'replaced'")
    op.drop_constraint(op.f("ck_attempts_status"), "attempts", type_="check")
    op.create_check_constraint(op.f("ck_attempts_status"), "attempts", OLD_STATUS)
    op.drop_constraint(op.f("ck_attempts_learner_note"), "attempts", type_="check")
    op.drop_constraint(op.f("fk_attempts_replaced_by_id_attempts"), "attempts", type_="foreignkey")
    op.drop_column("attempts", "replaced_by_id")
    op.drop_column("attempts", "learner_note")
