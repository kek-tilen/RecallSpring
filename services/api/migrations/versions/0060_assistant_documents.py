"""Documents an assistant wrote in the chat, kept at the learner's request (2026-12-04)

* ``sources.origin`` gains ``assistant``: a summary, table or worked example the assistant wrote and the learner
  asked to keep. It is material labelled as written by the assistant, never the learner's own note.

Downgrade: refused while such a document exists (it would lose who wrote it); otherwise drops the origin.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-04 23:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORIGINS_OLD = "origin IN ('upload','paste','import','web','transcribed')"
ORIGINS_NEW = "origin IN ('upload','paste','import','web','transcribed','assistant')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_sources_origin"), "sources", type_="check")
    op.create_check_constraint(op.f("ck_sources_origin"), "sources", ORIGINS_NEW)


def downgrade() -> None:
    made = op.get_bind().execute(sa.text("SELECT count(*) FROM sources WHERE origin = 'assistant'")).scalar()
    if made:
        raise RuntimeError(f"{made} documents were written by an assistant; downgrading would lose who wrote them.")
    op.drop_constraint(op.f("ck_sources_origin"), "sources", type_="check")
    op.create_check_constraint(op.f("ck_sources_origin"), "sources", ORIGINS_OLD)
