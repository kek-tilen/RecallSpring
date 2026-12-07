"""OpenAI as its own grading provider (ADR-016 §8, 2026-12-07)

* ``ai_grading_settings.provider`` and ``ai_grading_connections.provider`` also allow ``openai``: OpenAI itself at
  its one address, ``https://api.openai.com/v1``. It is offered on Cloud, where a free address ("OpenAI-compatible")
  is not.
* A connection that already points at ``https://api.openai.com/v1`` as "OpenAI-compatible" becomes ``openai`` once,
  with the same id, key, models, prices and spending; so does the settings row that mirrors it. Other addresses stay.

Downgrade: ``openai`` rows become ``openai_compatible`` at the same address again (what they were), then the
constraints go back.

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-07 21:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0070"
down_revision: str | None = "0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "provider IN ('azure_openai','openai_compatible','anthropic_api','foundry_anthropic')"
NEW = "provider IN ('azure_openai','openai','openai_compatible','anthropic_api','foundry_anthropic')"
TABLES = ("ai_grading_settings", "ai_grading_connections")
OPENAI_URL = "https://api.openai.com/v1"


def _constraints(rule: str) -> None:
    for table in TABLES:
        op.drop_constraint(op.f(f"ck_{table}_provider"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_provider"), table, rule)


def upgrade() -> None:
    _constraints(NEW)
    for table in TABLES:
        op.execute(
            f"UPDATE {table} SET provider = 'openai' "  # noqa: S608 - fixed table names
            f"WHERE provider = 'openai_compatible' AND base_url = '{OPENAI_URL}'"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(
            f"UPDATE {table} SET provider = 'openai_compatible' WHERE provider = 'openai'"  # noqa: S608 - fixed names
        )
    _constraints(OLD)
