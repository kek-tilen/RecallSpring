"""Several grading connections per learner (2026-11-29)

* ``ai_grading_connections``: one row per provider and address a learner grades with (provider, base URL, the key's
  last four characters, state and last error). The key itself stays in ``secrets_dir``, one file per connection.
* ``ai_grading_models.connection_id``: the connection each model is called through. A model name is unique within its
  connection (two Azure resources may both have a ``gpt-6-luna`` deployment).
* ``ai_usage_ledger.connection_id``: which connection a call went to (for "this month" per connection); emptied when
  the connection is removed.

Upgrade turns each learner's one connection (in ``ai_grading_settings``) into their first connection and attaches
their models and ledger rows to it. ``ai_grading_settings`` keeps the shared settings and still mirrors the default
model and its connection, and the key file ``grading-<user>.age`` stays the default connection's key, so the previous
version keeps grading with the default model after a rollback.

Downgrade refuses while a learner has more than one connection (remove the others in Settings › Assistants first),
so it deletes nothing.

Revision ID: 0049
Revises: 0048
Create Date: 2026-11-29 23:45:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
PROVIDERS = "provider IN ('azure_openai','openai_compatible','anthropic_api','foundry_anthropic')"


def upgrade() -> None:
    op.create_table(
        "ai_grading_connections",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("base_url", sa.String(300), nullable=False),
        sa.Column("key_hint", sa.String(8), nullable=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("last_error", sa.String(80), nullable=True),
        sa.Column("tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(PROVIDERS, name=op.f("ck_ai_grading_connections_provider")),
        sa.CheckConstraint("state IN ('working','not_working')", name=op.f("ck_ai_grading_connections_state")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_ai_grading_connections_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_grading_connections")),
        sa.UniqueConstraint("user_id", "provider", "base_url", name="uq_ai_grading_connections_address"),
    )
    op.create_index(op.f("ix_ai_grading_connections_user_id"), "ai_grading_connections", ["user_id"])

    op.add_column("ai_grading_models", sa.Column("connection_id", UUID, nullable=True))
    op.add_column("ai_usage_ledger", sa.Column("connection_id", UUID, nullable=True))

    # Each learner's one connection becomes their first.
    op.execute(
        """
        INSERT INTO ai_grading_connections
            (id, user_id, provider, base_url, key_hint, state, last_error, tested_at, created_at, updated_at)
        SELECT gen_random_uuid(), user_id, provider, base_url, key_hint, state, last_error, tested_at, created_at, now()
        FROM ai_grading_settings
        """
    )
    op.execute(
        """
        UPDATE ai_grading_models m SET connection_id = c.id
        FROM ai_grading_connections c WHERE c.user_id = m.user_id
        """
    )
    # Models without settings cannot be called (their learner removed the key): nothing to keep.
    op.execute("DELETE FROM ai_grading_models WHERE connection_id IS NULL")
    op.execute(
        """
        UPDATE ai_usage_ledger l SET connection_id = c.id
        FROM ai_grading_connections c WHERE c.user_id = l.user_id AND c.provider = l.provider
        """
    )

    op.alter_column("ai_grading_models", "connection_id", nullable=False)
    op.create_foreign_key(
        op.f("fk_ai_grading_models_connection_id_ai_grading_connections"),
        "ai_grading_models",
        "ai_grading_connections",
        ["connection_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(op.f("ix_ai_grading_models_connection_id"), "ai_grading_models", ["connection_id"])
    op.drop_constraint("uq_ai_grading_models_user_model", "ai_grading_models", type_="unique")
    op.create_unique_constraint(
        "uq_ai_grading_models_connection_model", "ai_grading_models", ["connection_id", "model"]
    )
    op.create_foreign_key(
        op.f("fk_ai_usage_ledger_connection_id_ai_grading_connections"),
        "ai_usage_ledger",
        "ai_grading_connections",
        ["connection_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    several = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT user_id FROM ai_grading_connections GROUP BY user_id HAVING count(*) > 1) s"
        )
    )
    if several:
        raise RuntimeError(
            f"{several} learner(s) grade with more than one connection. Remove the others in Settings › Assistants "
            "before going back."
        )
    op.drop_constraint(
        op.f("fk_ai_usage_ledger_connection_id_ai_grading_connections"), "ai_usage_ledger", type_="foreignkey"
    )
    op.drop_column("ai_usage_ledger", "connection_id")
    op.drop_constraint("uq_ai_grading_models_connection_model", "ai_grading_models", type_="unique")
    op.create_unique_constraint("uq_ai_grading_models_user_model", "ai_grading_models", ["user_id", "model"])
    op.drop_index(op.f("ix_ai_grading_models_connection_id"), table_name="ai_grading_models")
    op.drop_constraint(
        op.f("fk_ai_grading_models_connection_id_ai_grading_connections"), "ai_grading_models", type_="foreignkey"
    )
    op.drop_column("ai_grading_models", "connection_id")
    op.drop_index(op.f("ix_ai_grading_connections_user_id"), table_name="ai_grading_connections")
    op.drop_table("ai_grading_connections")
