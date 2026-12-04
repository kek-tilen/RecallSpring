"""Interest groups (2026-12-04): a course group of kind ``interest`` holds personal interests, one level only.

Upgrade: only the kind check of ``course_groups`` widens.

Downgrade: interests leave such groups (``group_id`` NULL) and the groups are removed; the check is restored.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-04 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS_OLD = "kind IN ('university','faculty','semester','other')"
KINDS_NEW = "kind IN ('university','faculty','semester','other','interest')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_course_groups_kind"), "course_groups", type_="check")
    op.create_check_constraint(op.f("ck_course_groups_kind"), "course_groups", KINDS_NEW)


def downgrade() -> None:
    op.execute(
        "UPDATE courses SET group_id = NULL WHERE group_id IN (SELECT id FROM course_groups WHERE kind = 'interest')"
    )
    op.execute("DELETE FROM course_groups WHERE kind = 'interest'")
    op.drop_constraint(op.f("ck_course_groups_kind"), "course_groups", type_="check")
    op.create_check_constraint(op.f("ck_course_groups_kind"), "course_groups", KINDS_OLD)
