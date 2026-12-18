"""Forgotten password by e-mail (ADR-016 §1, 2026-12-18): a link for a new password, and the mark of an address that
was put back from a message and not confirmed from inside the account since.

Rollback: open links for a new password stop working and their notices go; addresses, passwords and sign-ins stay.

Revision ID: 0078
Revises: 0077
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None

NAME = "ck_mail_codes_purpose"


def upgrade() -> None:
    op.add_column("users", sa.Column("email_put_back_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint(op.f(NAME), "mail_codes", type_="check")
    op.create_check_constraint(
        op.f(NAME), "mail_codes", "purpose IN ('join','confirm','undo','cancel_link','new_password')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM mail_codes WHERE purpose = 'new_password'")
    op.execute("DELETE FROM account_notices WHERE kind IN ('password_by_email','address_put_back')")
    op.drop_constraint(op.f(NAME), "mail_codes", type_="check")
    op.create_check_constraint(op.f(NAME), "mail_codes", "purpose IN ('join','confirm','undo','cancel_link')")
    op.drop_column("users", "email_put_back_at")
