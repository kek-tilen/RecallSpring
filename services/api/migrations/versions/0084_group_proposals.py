"""Changes an assistant proposes may archive or bring back a group with its courses (2026-12-21).

Revision ID: 0084
Revises: 0083
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0084"
down_revision: str | None = "0083"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = (
    "archive_files", "unarchive_files", "move_files", "archive_folder", "unarchive_folder", "archive_course",
    "unarchive_course", "delete_course", "restore_course", "delete_exam", "restore_exam", "merge_exams",
    "delete_facts", "restore_facts",
)  # fmt: skip
NEW = (*OLD, "archive_group", "unarchive_group")


def _kinds(kinds: tuple[str, ...]) -> str:
    return "kind IN (" + ",".join(f"'{k}'" for k in kinds) + ")"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_change_proposals_kind"), "change_proposals", type_="check")
    op.create_check_constraint(op.f("ck_change_proposals_kind"), "change_proposals", _kinds(NEW))


def downgrade() -> None:
    # Proposals about groups cannot exist in 0083; the groups and courses they changed stay as they are.
    op.execute("DELETE FROM change_proposals WHERE kind IN ('archive_group','unarchive_group')")
    op.drop_constraint(op.f("ck_change_proposals_kind"), "change_proposals", type_="check")
    op.create_check_constraint(op.f("ck_change_proposals_kind"), "change_proposals", _kinds(OLD))
