"""Facts imported from Anki (F1, 2026-12-05)

* ``facts.anki_key``: the Anki note id and card (``<guid>:<n>``) a fact was made from, so a deck imported again
  updates its facts instead of adding them twice. Null for every other fact.
* ``fact_answers.mode`` gains ``anki``: the learner's own Anki review history, when they chose to keep it; one
  counted answer per local day, replayed through the same FSRS-6 schedule as answers given here.

Downgrade: refused while imported history exists (the schedule of those facts would change); otherwise drops the
column and the mode.

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-05 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODES_OLD = "mode IN ('typed','shown')"
MODES_NEW = "mode IN ('typed','shown','anki')"


def upgrade() -> None:
    op.add_column("facts", sa.Column("anki_key", sa.String(length=120), nullable=True))
    op.create_index("ix_facts_user_anki_key", "facts", ["user_id", "anki_key"])
    op.drop_constraint(op.f("ck_fact_answers_mode"), "fact_answers", type_="check")
    op.create_check_constraint(op.f("ck_fact_answers_mode"), "fact_answers", MODES_NEW)


def downgrade() -> None:
    kept = op.get_bind().execute(sa.text("SELECT count(*) FROM fact_answers WHERE mode = 'anki'")).scalar()
    if kept:
        raise RuntimeError(f"{kept} answers from Anki exist; downgrading would change those facts' schedules.")
    op.drop_constraint(op.f("ck_fact_answers_mode"), "fact_answers", type_="check")
    op.create_check_constraint(op.f("ck_fact_answers_mode"), "fact_answers", MODES_OLD)
    op.drop_index("ix_facts_user_anki_key", table_name="facts")
    op.drop_column("facts", "anki_key")
