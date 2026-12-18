"""E-mail: a learner's confirmed address, codes sent to an address, and the messages waiting to be sent
(ADR-016 §1, 2026-12-18).

Rollback: the confirmed addresses, open codes and unsent messages are lost; accounts and sign-ins stay.

Revision ID: 0077
Revises: 0076
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None


def _time(name: str, nullable: bool = True, now: bool = False) -> sa.Column:
    default = sa.text("now()") if now else None
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=default)


def upgrade() -> None:
    op.add_column("users", sa.Column("email", sa.String(254), nullable=True))
    op.add_column("users", _time("email_confirmed_at"))
    op.create_index("uq_users_email_folded", "users", [sa.text("lower(email)")], unique=True)
    op.add_column("invitations", sa.Column("email", sa.String(254), nullable=True))

    op.create_table(
        "mail_codes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("invitation_id", sa.UUID(), nullable=True),
        sa.Column("link_id", sa.UUID(), nullable=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("code_sha256", sa.String(64), nullable=False),
        sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default="0"),
        _time("created_at", nullable=False, now=True),
        _time("expires_at", nullable=False),
        _time("used_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mail_codes")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_mail_codes_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["invitation_id"],
            ["invitations.id"],
            name=op.f("fk_mail_codes_invitation_id_invitations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["sign_in_links.id"], name=op.f("fk_mail_codes_link_id_sign_in_links"), ondelete="CASCADE"
        ),
        sa.CheckConstraint("purpose IN ('join','confirm','undo','cancel_link')", name=op.f("ck_mail_codes_purpose")),
    )
    for column in ("user_id", "invitation_id", "link_id", "code_sha256"):
        op.create_index(op.f(f"ix_mail_codes_{column}"), "mail_codes", [column])
    op.create_index("ix_mail_codes_email_folded", "mail_codes", [sa.text("lower(email)")])

    op.create_table(
        "mail_messages",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("invitation_id", sa.UUID(), nullable=True),
        sa.Column("to_email", sa.String(254), nullable=True),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default="0"),
        _time("created_at", nullable=False, now=True),
        _time("next_try_at", nullable=False),
        _time("expires_at"),
        _time("sent_at"),
        _time("failed_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mail_messages")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_mail_messages_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["invitation_id"],
            ["invitations.id"],
            name=op.f("fk_mail_messages_invitation_id_invitations"),
            ondelete="CASCADE",
        ),
    )
    for column in ("user_id", "invitation_id", "created_at"):
        op.create_index(op.f(f"ix_mail_messages_{column}"), "mail_messages", [column])


def downgrade() -> None:
    op.drop_table("mail_messages")
    op.drop_table("mail_codes")
    op.drop_column("invitations", "email")
    op.drop_index("uq_users_email_folded", table_name="users")
    op.drop_column("users", "email_confirmed_at")
    op.drop_column("users", "email")
