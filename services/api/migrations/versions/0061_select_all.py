"""Closed questions with several correct options, "select all that apply" (F2, 2026-12-05)

* ``questions.question_type`` gains ``multi``: the answer key is ``rubric.correct_options``; ``rubric.count_display``
  (hidden, points, shown) overrides the course's default for that question.
* ``attempts.selected_options``: the options the learner ticked.
* ``courses.select_all_rule`` (no_penalty, penalty, voids) and ``courses.select_all_count`` (hidden, points,
  shown): the course's exam style; null = no_penalty and hidden. ``courses.select_all_suggestion``: what an assistant
  suggested from an old paper, with its evidence, until the learner confirms or sets it aside.

Each grade keeps the rule and the count display it was made with (``assessments.rubric_scores``); nothing is
regraded.

Downgrade: refused while a select-all question exists (its answer key and answers would lose their meaning);
otherwise drops the columns and the type.

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-05 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TYPES_OLD = "question_type IN ('open','mcq')"
TYPES_NEW = "question_type IN ('open','mcq','multi')"
RULES = "select_all_rule IS NULL OR select_all_rule IN ('no_penalty','penalty','voids')"
COUNTS = "select_all_count IS NULL OR select_all_count IN ('hidden','points','shown')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_questions_question_type"), "questions", type_="check")
    op.create_check_constraint(op.f("ck_questions_question_type"), "questions", TYPES_NEW)
    op.add_column("attempts", sa.Column("selected_options", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("courses", sa.Column("select_all_rule", sa.String(length=12), nullable=True))
    op.add_column("courses", sa.Column("select_all_count", sa.String(length=8), nullable=True))
    op.add_column("courses", sa.Column("select_all_suggestion", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.create_check_constraint(op.f("ck_courses_select_all_rule"), "courses", RULES)
    op.create_check_constraint(op.f("ck_courses_select_all_count"), "courses", COUNTS)


def downgrade() -> None:
    made = op.get_bind().execute(sa.text("SELECT count(*) FROM questions WHERE question_type = 'multi'")).scalar()
    if made:
        raise RuntimeError(f"{made} select-all questions exist; downgrading would lose their answer keys.")
    op.drop_constraint(op.f("ck_courses_select_all_count"), "courses", type_="check")
    op.drop_constraint(op.f("ck_courses_select_all_rule"), "courses", type_="check")
    op.drop_column("courses", "select_all_suggestion")
    op.drop_column("courses", "select_all_count")
    op.drop_column("courses", "select_all_rule")
    op.drop_column("attempts", "selected_options")
    op.drop_constraint(op.f("ck_questions_question_type"), "questions", type_="check")
    op.create_check_constraint(op.f("ck_questions_question_type"), "questions", TYPES_OLD)
