"""Assistants sign in to RecallSpring (OAuth, ADR-016 §9, 2026-12-07)

* ``oauth_clients``: apps that may ask a learner to sign in, known by their metadata address or registered here.
  Public clients only (no secrets). Shared by every learner; no learner data.
* ``oauth_grants``: a sign-in (one learner allowed one app), listed in Settings with Disconnect.
* ``oauth_tokens``: access tokens (one hour) and refresh tokens (30 days, each used once). SHA-256 hashes only.
* ``oauth_requests``: one sign-in request (ten minutes), the learner's answer and the one-time code (a minute).

Downgrade: drops the four tables. Assistants that signed in lose access at once and have to use a connector token
again; connector tokens and every learner record stay.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-07 23:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0071"
down_revision: str | None = "0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _when(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _created() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "oauth_clients",
        sa.Column("id", UUID, nullable=False),
        sa.Column("client_id", sa.String(512), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("client_name", sa.String(100), nullable=False),
        sa.Column("redirect_uris", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        _created(),
        _when("fetched_at"),
        _when("last_used_at"),
        sa.CheckConstraint("kind IN ('metadata','registered')", name=op.f("ck_oauth_clients_kind")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oauth_clients")),
        sa.UniqueConstraint("client_id", name=op.f("uq_oauth_clients_client_id")),
    )
    op.create_table(
        "oauth_grants",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("client_row_id", UUID, nullable=False),
        sa.Column("assistant", sa.String(20), nullable=False),
        sa.Column("client_name", sa.String(100), nullable=False),
        sa.Column("return_host", sa.String(255), nullable=False),
        sa.Column("resource", sa.String(300), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        _created(),
        _when("last_used_at"),
        _when("ended_at"),
        sa.Column("end_reason", sa.String(30), nullable=True),
        sa.CheckConstraint(
            "assistant IN ('claude','codex','antigravity','chatgpt','other')", name=op.f("ck_oauth_grants_assistant")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_oauth_grants_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["client_row_id"],
            ["oauth_clients.id"],
            name=op.f("fk_oauth_grants_client_row_id_oauth_clients"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oauth_grants")),
    )
    op.create_index(op.f("ix_oauth_grants_user_id"), "oauth_grants", ["user_id"])
    op.create_index(op.f("ix_oauth_grants_client_row_id"), "oauth_grants", ["client_row_id"])
    op.create_table(
        "oauth_tokens",
        sa.Column("id", UUID, nullable=False),
        sa.Column("grant_id", UUID, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _created(),
        _when("expires_at", nullable=False),
        _when("used_at"),
        sa.CheckConstraint("kind IN ('access','refresh')", name=op.f("ck_oauth_tokens_kind")),
        sa.ForeignKeyConstraint(
            ["grant_id"], ["oauth_grants.id"], name=op.f("fk_oauth_tokens_grant_id_oauth_grants"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oauth_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_oauth_tokens_token_hash")),
    )
    op.create_index(op.f("ix_oauth_tokens_grant_id"), "oauth_tokens", ["grant_id"])
    op.create_table(
        "oauth_requests",
        sa.Column("id", UUID, nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("client_row_id", UUID, nullable=False),
        sa.Column("redirect_uri", sa.String(2048), nullable=False),
        sa.Column("code_challenge", sa.String(128), nullable=False),
        sa.Column("state", sa.String(1024), nullable=True),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("resource", sa.String(300), nullable=False),
        _created(),
        _when("expires_at", nullable=False),
        sa.Column("user_id", UUID, nullable=True),
        sa.Column("decision", sa.String(10), nullable=True),
        _when("decided_at"),
        sa.Column("code_hash", sa.String(64), nullable=True),
        _when("code_expires_at"),
        _when("exchanged_at"),
        sa.Column("grant_id", UUID, nullable=True),
        sa.CheckConstraint(
            "decision IS NULL OR decision IN ('allowed','denied')", name=op.f("ck_oauth_requests_decision")
        ),
        sa.ForeignKeyConstraint(
            ["client_row_id"],
            ["oauth_clients.id"],
            name=op.f("fk_oauth_requests_client_row_id_oauth_clients"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_oauth_requests_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["grant_id"], ["oauth_grants.id"], name=op.f("fk_oauth_requests_grant_id_oauth_grants"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oauth_requests")),
        sa.UniqueConstraint("request_hash", name=op.f("uq_oauth_requests_request_hash")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_oauth_requests_code_hash")),
    )
    op.create_index(op.f("ix_oauth_requests_client_row_id"), "oauth_requests", ["client_row_id"])
    op.create_index(op.f("ix_oauth_requests_user_id"), "oauth_requests", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_oauth_requests_user_id"), table_name="oauth_requests")
    op.drop_index(op.f("ix_oauth_requests_client_row_id"), table_name="oauth_requests")
    op.drop_table("oauth_requests")
    op.drop_index(op.f("ix_oauth_tokens_grant_id"), table_name="oauth_tokens")
    op.drop_table("oauth_tokens")
    op.drop_index(op.f("ix_oauth_grants_client_row_id"), table_name="oauth_grants")
    op.drop_index(op.f("ix_oauth_grants_user_id"), table_name="oauth_grants")
    op.drop_table("oauth_grants")
    op.drop_table("oauth_clients")
