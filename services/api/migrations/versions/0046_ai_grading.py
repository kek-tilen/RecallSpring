"""Grading in the app with the learner's own key (2026-11-29)

* ``ai_grading_settings``: one row per learner who added a key: the provider (Azure OpenAI or another
  OpenAI-compatible service), its address, the model or deployment, the price per million tokens, the monthly limit
  in USD, when answers are graded (right away, when asked, or left for the assistant) and whether the key works.
  The key itself is never in the database: it is kept encrypted in the server's secrets folder (ai/keys.py).
* ``ai_usage_ledger``: one row per call with that key: tokens and cost in USD, never any text.

No existing row changes on upgrade.

Downgrade drops both tables: the settings and the record of what grading cost. Grades already given stay (they are
ordinary assessments). The encrypted key files stay in the secrets folder until the learner removes the key in a
newer version, or the owner deletes ``secrets/grading-*.age``.

Revision ID: 0046
Revises: 0045
Create Date: 2026-11-29 22:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "ai_grading_settings",
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("base_url", sa.String(300), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("reported_model", sa.String(120), nullable=True),
        sa.Column("price_in_per_mtok", sa.Numeric(10, 4), nullable=False),
        sa.Column("price_out_per_mtok", sa.Numeric(10, 4), nullable=False),
        sa.Column("monthly_limit_usd", sa.Numeric(8, 2), nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("key_hint", sa.String(8), nullable=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("last_error", sa.String(80), nullable=True),
        sa.Column("tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "provider IN ('azure_openai','openai_compatible')", name=op.f("ck_ai_grading_settings_provider")
        ),
        sa.CheckConstraint("mode IN ('right_away','when_asked','assistant')", name=op.f("ck_ai_grading_settings_mode")),
        sa.CheckConstraint("state IN ('working','not_working')", name=op.f("ck_ai_grading_settings_state")),
        sa.CheckConstraint(
            "monthly_limit_usd > 0 AND monthly_limit_usd <= 1000", name=op.f("ck_ai_grading_settings_monthly_limit")
        ),
        sa.CheckConstraint(
            "price_in_per_mtok >= 0 AND price_out_per_mtok >= 0", name=op.f("ck_ai_grading_settings_prices")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_ai_grading_settings_user_id_users")),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_ai_grading_settings")),
    )
    op.create_table(
        "ai_usage_ledger",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("task", sa.String(20), nullable=False),
        sa.Column("attempt_id", UUID, nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cached_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("task IN ('evaluation','test')", name=op.f("ck_ai_usage_ledger_task")),
        sa.CheckConstraint("outcome IN ('pending','ok','failed')", name=op.f("ck_ai_usage_ledger_outcome")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_ai_usage_ledger_user_id_users")),
        sa.ForeignKeyConstraint(["attempt_id"], ["attempts.id"], name=op.f("fk_ai_usage_ledger_attempt_id_attempts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_usage_ledger")),
    )
    op.create_index(op.f("ix_ai_usage_ledger_user_id"), "ai_usage_ledger", ["user_id"])
    op.create_index("ix_ai_usage_ledger_user_created", "ai_usage_ledger", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_ai_usage_ledger_user_created", table_name="ai_usage_ledger")
    op.drop_index(op.f("ix_ai_usage_ledger_user_id"), table_name="ai_usage_ledger")
    op.drop_table("ai_usage_ledger")
    op.drop_table("ai_grading_settings")
