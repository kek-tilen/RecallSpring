"""Facts: no limit on new facts a day, and "learning" until recalled on a later day (2026-11-30)

* ``courses.facts_new_per_day``: 1-200 instead of 1-100, and NULL = no limit (all new facts can come the same day).
  ``facts_boost_per_day`` 1-200 too.
* ``facts.state``: a fact right only on the day it was learnt is "learning", not "recalled" (it becomes recalled when
  it is right on a later day). With one counted answer a day, that is every recalled fact with fewer than 2 counted
  answers. Only the word changes; due dates stay as they are.

Downgrade: no limit becomes 100, numbers above 100 become 100, the column is NOT NULL again and the old checks are
restored. The states stay as they are; the old rule rewrites a fact's state at its next counted answer.

Revision ID: 0053
Revises: 0052
Create Date: 2026-11-30 22:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_courses_facts_new_per_day"), "courses", type_="check")
    op.alter_column("courses", "facts_new_per_day", existing_type=sa.SmallInteger(), nullable=True)
    op.create_check_constraint(
        op.f("ck_courses_facts_new_per_day"),
        "courses",
        "(facts_new_per_day IS NULL OR facts_new_per_day BETWEEN 1 AND 200)"
        " AND (facts_boost_per_day IS NULL OR facts_boost_per_day BETWEEN 1 AND 200)",
    )
    op.execute("UPDATE facts SET state = 'learning' WHERE state = 'recalled' AND reviews < 2")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_courses_facts_new_per_day"), "courses", type_="check")
    op.execute("UPDATE courses SET facts_new_per_day = 100 WHERE facts_new_per_day IS NULL OR facts_new_per_day > 100")
    op.execute("UPDATE courses SET facts_boost_per_day = 100 WHERE facts_boost_per_day > 100")
    op.alter_column("courses", "facts_new_per_day", existing_type=sa.SmallInteger(), nullable=False)
    op.create_check_constraint(
        op.f("ck_courses_facts_new_per_day"),
        "courses",
        "facts_new_per_day BETWEEN 1 AND 100"
        " AND (facts_boost_per_day IS NULL OR facts_boost_per_day BETWEEN 1 AND 100)",
    )
