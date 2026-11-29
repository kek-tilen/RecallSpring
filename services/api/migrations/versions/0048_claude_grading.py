"""Grading with Claude: two more providers and thinking per model (2026-11-29)

* ``ai_grading_settings.provider`` also allows ``anthropic_api`` (the Claude API) and ``foundry_anthropic`` (Claude in
  Microsoft Foundry).
* ``ai_grading_models.effort``: how much a Claude model thinks before it grades (``low``, ``medium``, ``high``);
  empty means low. Other providers ignore it.

The previous version keeps working with Azure OpenAI and OpenAI-compatible settings. Downgrade refuses while a
learner still has a Claude connection (remove it in Settings › Assistants first), so no settings are deleted by it.

Revision ID: 0048
Revises: 0047
Create Date: 2026-11-29 23:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "provider IN ('azure_openai','openai_compatible')"
NEW = "provider IN ('azure_openai','openai_compatible','anthropic_api','foundry_anthropic')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_ai_grading_settings_provider"), "ai_grading_settings", type_="check")
    op.create_check_constraint(op.f("ck_ai_grading_settings_provider"), "ai_grading_settings", NEW)
    op.add_column("ai_grading_models", sa.Column("effort", sa.String(10), nullable=True))
    op.create_check_constraint(
        op.f("ck_ai_grading_models_effort"), "ai_grading_models", "effort IS NULL OR effort IN ('low','medium','high')"
    )


def downgrade() -> None:
    claude = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM ai_grading_settings WHERE provider IN ('anthropic_api','foundry_anthropic')")
    )
    if claude:
        raise RuntimeError(
            f"{claude} learner(s) grade with Claude. Remove that connection in Settings › Assistants before going back."
        )
    op.drop_constraint(op.f("ck_ai_grading_models_effort"), "ai_grading_models", type_="check")
    op.drop_column("ai_grading_models", "effort")
    op.drop_constraint(op.f("ck_ai_grading_settings_provider"), "ai_grading_settings", type_="check")
    op.create_check_constraint(op.f("ck_ai_grading_settings_provider"), "ai_grading_settings", OLD)
