"""Two-step sign-in (ADR-016 §1, 2026-12-18): the second step, its recovery codes, and the operator's request to take
it off an account whose learner lost everything (72 hours, can be cancelled).

Rollback: **two-step sign-in is turned off for everyone**, since the version before does not ask for it; passwords,
passkeys and addresses stay. Signed-in sessions go on. So a script goes back only when it was told to
(docs/update-and-rollback.md).

Revision ID: 0079
Revises: 0078
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None

NAME = "ck_mail_codes_purpose"
BEFORE = "purpose IN ('join','confirm','undo','cancel_link','new_password')"
AFTER = "purpose IN ('join','confirm','undo','cancel_link','new_password','cancel_removal')"
UUID = postgresql.UUID(as_uuid=True)


def _id() -> sa.Column[object]:
    return sa.Column("id", UUID, server_default=sa.text("gen_random_uuid()"), nullable=False)


def _user() -> sa.Column[object]:
    return sa.Column("user_id", UUID, nullable=False)


def _time(name: str, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "second_steps",
        _id(),
        _user(),
        _time("turned_on_at", nullable=False),
        sa.Column("app_secret", sa.LargeBinary(), nullable=True),
        _time("app_added_at"),
        sa.Column("app_last_step", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("app_failures", sa.SmallInteger(), server_default="0", nullable=False),
        _time("codes_made_at", nullable=False),
        sa.Column("codes_restored", sa.Boolean(), server_default="false", nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_second_steps")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_second_steps_user_id_users"), ondelete="CASCADE"
        ),
        sa.UniqueConstraint("user_id", name=op.f("uq_second_steps_user_id")),
    )
    op.create_table(
        "recovery_codes",
        _id(),
        _user(),
        sa.Column("code_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _time("used_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recovery_codes")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_recovery_codes_user_id_users"), ondelete="CASCADE"
        ),
        sa.UniqueConstraint("code_sha256", name=op.f("uq_recovery_codes_code_sha256")),
    )
    op.create_index(op.f("ix_recovery_codes_user_id"), "recovery_codes", ["user_id"])
    op.create_table(
        "second_step_removals",
        _id(),
        _user(),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("checked", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _time("due_at", nullable=False),
        _time("cancelled_at"),
        _time("done_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_second_step_removals")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_second_step_removals_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_second_step_removals_created_by_users"), ondelete="SET NULL"
        ),
    )
    op.create_index(op.f("ix_second_step_removals_user_id"), "second_step_removals", ["user_id"])
    op.create_index(
        "uq_second_step_removals_open",
        "second_step_removals",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("cancelled_at IS NULL AND done_at IS NULL"),
    )
    for table in ("account_notices", "mail_codes"):
        op.add_column(table, sa.Column("removal_id", UUID, nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_removal_id_second_step_removals"),
            table,
            "second_step_removals",
            ["removal_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(op.f(f"ix_{table}_removal_id"), table, ["removal_id"])
    op.drop_constraint(op.f(NAME), "mail_codes", type_="check")
    op.create_check_constraint(op.f(NAME), "mail_codes", AFTER)


def downgrade() -> None:
    op.execute("DELETE FROM mail_codes WHERE purpose = 'cancel_removal'")
    op.execute("DELETE FROM account_notices WHERE kind LIKE 'second\\_step%'")
    op.drop_constraint(op.f(NAME), "mail_codes", type_="check")
    op.create_check_constraint(op.f(NAME), "mail_codes", BEFORE)
    for table in ("mail_codes", "account_notices"):
        op.drop_index(op.f(f"ix_{table}_removal_id"), table_name=table)
        op.drop_constraint(op.f(f"fk_{table}_removal_id_second_step_removals"), table, type_="foreignkey")
        op.drop_column(table, "removal_id")
    op.drop_table("second_step_removals")
    op.drop_table("recovery_codes")
    op.drop_table("second_steps")
