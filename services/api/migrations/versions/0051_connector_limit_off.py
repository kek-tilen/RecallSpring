"""The connector's daily limit can go up to 500 % or be turned off (2026-11-30)

* ``users.connector_limit_percent``: 1-500 instead of 1-100 (the default stays 100 % of 600 requests a day).
* ``users.connector_limit_off``: the learner turned the daily limit off, after a warning (default false).

A server can allow less (``RS_CONNECTOR_MAX_PERCENT``, ``RS_CONNECTOR_LIMIT_OFF_ALLOWED``); those are settings, not
data.

Downgrade: percentages above 100 become 100 and the limit is on again; then the old check is restored.

Revision ID: 0051
Revises: 0050
Create Date: 2026-11-30 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_users_connector_limit_percent"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_connector_limit_percent"), "users", "connector_limit_percent BETWEEN 1 AND 500"
    )
    op.add_column(
        "users", sa.Column("connector_limit_off", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("users", "connector_limit_off")
    op.execute("UPDATE users SET connector_limit_percent = 100 WHERE connector_limit_percent > 100")
    op.drop_constraint(op.f("ck_users_connector_limit_percent"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_connector_limit_percent"), "users", "connector_limit_percent BETWEEN 1 AND 100"
    )
