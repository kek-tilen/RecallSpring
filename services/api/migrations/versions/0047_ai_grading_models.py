"""Several models for grading in the app (2026-11-29)

* ``ai_grading_models``: the models (Azure deployments, or model names) a learner grades with through their one
  connection, each with its own price per million tokens and the model the provider reported when it was tested.
* ``ai_grading_settings.default_model_id``: the model that grades by default.
* ``ai_grading_settings.harder_model_id``: optional; the model for harder questions (Bloom 4-5).

Upgrade copies each learner's current model into ``ai_grading_models`` and makes it the default. The model and price
columns of ``ai_grading_settings`` stay and keep the default model's values, so the previous version still works.

Downgrade drops the two columns and the table: the default model stays in ``ai_grading_settings``; the other models
are forgotten (grades given with them stay, they are ordinary assessments).

Revision ID: 0047
Revises: 0046
Create Date: 2026-11-29 23:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "ai_grading_models",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("reported_model", sa.String(120), nullable=True),
        sa.Column("price_in_per_mtok", sa.Numeric(10, 4), nullable=False),
        sa.Column("price_out_per_mtok", sa.Numeric(10, 4), nullable=False),
        sa.Column("tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "price_in_per_mtok >= 0 AND price_out_per_mtok >= 0", name=op.f("ck_ai_grading_models_prices")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_ai_grading_models_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_grading_models")),
        sa.UniqueConstraint("user_id", "model", name="uq_ai_grading_models_user_model"),
    )
    op.create_index(op.f("ix_ai_grading_models_user_id"), "ai_grading_models", ["user_id"])
    op.add_column("ai_grading_settings", sa.Column("default_model_id", UUID, nullable=True))
    op.add_column("ai_grading_settings", sa.Column("harder_model_id", UUID, nullable=True))
    op.create_foreign_key(
        op.f("fk_ai_grading_settings_default_model_id_ai_grading_models"),
        "ai_grading_settings",
        "ai_grading_models",
        ["default_model_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_ai_grading_settings_harder_model_id_ai_grading_models"),
        "ai_grading_settings",
        "ai_grading_models",
        ["harder_model_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Each learner's current model becomes their first, default model.
    op.execute(
        """
        INSERT INTO ai_grading_models
            (id, user_id, model, reported_model, price_in_per_mtok, price_out_per_mtok, tested_at, created_at)
        SELECT gen_random_uuid(), user_id, model, reported_model, price_in_per_mtok, price_out_per_mtok, tested_at,
               created_at
        FROM ai_grading_settings
        """
    )
    op.execute(
        """
        UPDATE ai_grading_settings s SET default_model_id = m.id
        FROM ai_grading_models m WHERE m.user_id = s.user_id AND m.model = s.model
        """
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_ai_grading_settings_harder_model_id_ai_grading_models"), "ai_grading_settings", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_ai_grading_settings_default_model_id_ai_grading_models"), "ai_grading_settings", type_="foreignkey"
    )
    op.drop_column("ai_grading_settings", "harder_model_id")
    op.drop_column("ai_grading_settings", "default_model_id")
    op.drop_index(op.f("ix_ai_grading_models_user_id"), table_name="ai_grading_models")
    op.drop_table("ai_grading_models")
