"""Facts answered in an assistant's chat (2026-12-06)

* ``fact_answers.mode`` gains ``chat``: an answer the learner gave in the chat, passed on by the assistant as they
  wrote it and checked like a typed one, without a model. Kept apart from ``typed`` so it is clear the app did not
  see the learner type it.

Downgrade: refused while answers from the chat exist (their record would change); otherwise drops the mode.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-06 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MODES_OLD = "mode IN ('typed','shown','anki')"
MODES_NEW = "mode IN ('typed','shown','anki','chat')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_fact_answers_mode"), "fact_answers", type_="check")
    op.create_check_constraint(op.f("ck_fact_answers_mode"), "fact_answers", MODES_NEW)


def downgrade() -> None:
    kept = op.get_bind().execute(sa.text("SELECT count(*) FROM fact_answers WHERE mode = 'chat'")).scalar()
    if kept:
        raise RuntimeError(f"{kept} fact answers from a chat exist; downgrading would change how they were recorded.")
    op.drop_constraint(op.f("ck_fact_answers_mode"), "fact_answers", type_="check")
    op.create_check_constraint(op.f("ck_fact_answers_mode"), "fact_answers", MODES_OLD)
