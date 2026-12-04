"""Learn first can be turned off (2026-12-04)

* ``users.learn_first``: when true (the default, today's rule) assistants may ask questions and make simulations only
  on concepts the learner has studied; when false they may also ask about concepts not studied yet, which stay
  ``not_studied`` until the learner studies them.
* ``concepts.practised_before_studied``: set when an assistant asks about a concept not studied yet (Learn first
  off). For such a concept an answer alone no longer counts as studied: it becomes studied with a Solid or Transfer
  grade (``study_source = 'practice'``), a summary, or the learner's word.

Downgrade: drops both columns and the ``practice`` source (those concepts keep ``studied``, with no source; everyone
is back on learn first).

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-04 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


SOURCES_OLD = "study_source IS NULL OR study_source IN ('session','self_report','diagnostic')"
SOURCES_NEW = "study_source IS NULL OR study_source IN ('session','self_report','diagnostic','practice')"


def upgrade() -> None:
    op.add_column("users", sa.Column("learn_first", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column(
        "concepts", sa.Column("practised_before_studied", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.drop_constraint(op.f("ck_concepts_study_source"), "concepts", type_="check")
    op.create_check_constraint(op.f("ck_concepts_study_source"), "concepts", SOURCES_NEW)


def downgrade() -> None:
    op.execute("UPDATE concepts SET study_source = NULL WHERE study_source = 'practice'")
    op.drop_constraint(op.f("ck_concepts_study_source"), "concepts", type_="check")
    op.create_check_constraint(op.f("ck_concepts_study_source"), "concepts", SOURCES_OLD)
    op.drop_column("concepts", "practised_before_studied")
    op.drop_column("users", "learn_first")
