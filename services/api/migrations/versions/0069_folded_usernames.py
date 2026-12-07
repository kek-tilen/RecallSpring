"""Sign-in names in small letters (ADR-016 §10, 2026-12-07)

* Every ``users.username`` becomes small letters, so "Ana.B" and "ana.b" are one account for sign-in, the sign-in
  limits and folder names.
* ``ck_users_username_folded``: names stay that way.

Before changing anything the migration looks for names that differ only in capitals. If there are any it stops,
lists them and changes nothing: rename one with ``recallspring rename-user OLD NEW``, then run the update again.

Downgrade: drops the check. The names stay in small letters (the earlier spelling is not kept); sign-in in older
versions then needs the small-letter name.

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-07 20:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    clashes = (
        conn.execute(
            sa.text(
                "SELECT string_agg(username, ', ' ORDER BY username) FROM users "
                "GROUP BY lower(username) HAVING count(*) > 1"
            )
        )
        .scalars()
        .all()
    )
    if clashes:
        listed = "\n".join(f"  {names}" for names in clashes)
        raise RuntimeError(
            "Sign-in names must differ in more than capitals before this update:\n"
            f"{listed}\n"
            "Rename one of them (recallspring rename-user OLD NEW), then run the update again. Nothing was changed."
        )
    op.execute("UPDATE users SET username = lower(username) WHERE username <> lower(username)")
    op.create_check_constraint(op.f("ck_users_username_folded"), "users", "username = lower(username)")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_username_folded"), "users", type_="check")
