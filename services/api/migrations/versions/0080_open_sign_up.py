"""Open sign-up (ADR-016 §1, 2026-12-19): whether anybody may make an account and how many, sign-ups that were started,
how each account was made, and the version of the terms of use its learner accepted.

Rollback: sign-up is closed and started sign-ups are lost; accounts that were made stay. Which terms a learner accepted
and how an account was made are lost (the audit still says both).

Revision ID: 0080
Revises: 0079
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0080"
down_revision = "0079"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def _time(name: str, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "open_sign_up",
        sa.Column("id", UUID, nullable=False),
        sa.Column("single", sa.Boolean(), server_default="true", nullable=False),
        _time("opened_at"),
        sa.Column("total_limit", sa.Integer(), nullable=False),
        sa.Column("daily_limit", sa.Integer(), nullable=False),
        sa.CheckConstraint("single", name=op.f("ck_open_sign_up_single")),
        sa.CheckConstraint("total_limit >= 1 AND daily_limit >= 1", name=op.f("ck_open_sign_up_limits")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_open_sign_up")),
        sa.UniqueConstraint("single", name=op.f("uq_open_sign_up_single")),
    )
    op.create_table(
        "sign_ups",
        sa.Column("id", UUID, nullable=False),
        sa.Column("token_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _time("expires_at", nullable=False),
        _time("used_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sign_ups")),
        sa.UniqueConstraint("token_sha256", name=op.f("uq_sign_ups_token_sha256")),
    )
    op.add_column("mail_codes", sa.Column("sign_up_id", UUID, nullable=True))
    op.create_foreign_key(
        op.f("fk_mail_codes_sign_up_id_sign_ups"), "mail_codes", "sign_ups", ["sign_up_id"], ["id"], ondelete="CASCADE"
    )
    op.create_index(op.f("ix_mail_codes_sign_up_id"), "mail_codes", ["sign_up_id"])

    op.add_column("users", sa.Column("joined_by", sa.String(16), nullable=True))
    op.add_column("users", sa.Column("terms_version", sa.SmallInteger(), nullable=True))
    op.add_column("users", _time("terms_accepted_at"))
    op.create_check_constraint(
        op.f("ck_users_joined_by"), "users", "joined_by IS NULL OR joined_by IN ('invitation','sign_up')"
    )
    op.execute("UPDATE users SET joined_by = 'invitation' WHERE id IN (SELECT used_by FROM invitations)")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_joined_by"), "users", type_="check")
    for column in ("terms_accepted_at", "terms_version", "joined_by"):
        op.drop_column("users", column)
    op.drop_index(op.f("ix_mail_codes_sign_up_id"), table_name="mail_codes")
    op.drop_constraint(op.f("fk_mail_codes_sign_up_id_sign_ups"), "mail_codes", type_="foreignkey")
    op.execute("DELETE FROM mail_codes WHERE sign_up_id IS NOT NULL")
    op.drop_column("mail_codes", "sign_up_id")
    op.drop_table("sign_ups")
    op.drop_table("open_sign_up")
