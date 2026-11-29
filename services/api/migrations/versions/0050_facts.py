"""Facts: things to learn by heart (ADR-015, 2026-11-29)

* ``facts``: a short question with one short answer and its accepted variants, in a course (optionally a concept and a
  group such as "Ports"), with the sections it comes from. ``pair_id`` links a fact asked both ways. The schedule
  columns are a cache of the FSRS-6 replay of the fact's counted answers (``learning/facts.py``), rebuilt on every
  counted answer. Removing a fact sets ``deleted_at`` (restorable).
* ``fact_answers``: every answer as written, saved before it is checked, with the check's result and the learner's
  decision (for a close answer or a shown one) and whether it counted for the schedule (the day's first decided one).
* ``courses.facts_new_per_day`` (default 15) and ``facts_boost_per_day`` / ``facts_boost_until``: more new facts a day
  until an exam, only when the learner accepted it.

Additive only: downgrade drops the two tables and the three columns (facts and their answers are lost; take a backup
first).

Revision ID: 0050
Revises: 0049
Create Date: 2026-11-30 10:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB


def upgrade() -> None:
    op.create_table(
        "facts",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("course_id", UUID, nullable=False),
        sa.Column("concept_id", UUID, nullable=True),
        sa.Column("group_name", sa.String(80), nullable=True),
        sa.Column("prompt", sa.String(500), nullable=False),
        sa.Column("answer", sa.String(200), nullable=False),
        sa.Column("accepted", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("pair_id", UUID, nullable=True),
        sa.Column("source_refs", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("provenance", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("state", sa.String(10), server_default="new", nullable=False),
        sa.Column("due_on", sa.Date(), nullable=True),
        sa.Column("introduced_on", sa.Date(), nullable=True),
        sa.Column("last_review_on", sa.Date(), nullable=True),
        sa.Column("stability", sa.Float(), nullable=True),
        sa.Column("difficulty", sa.Float(), nullable=True),
        sa.Column("reviews", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("lapses", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("policy_version", sa.String(30), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("state IN ('new','learning','recalled')", name=op.f("ck_facts_state")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_facts_user_id_users")),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], name=op.f("fk_facts_course_id_courses")),
        sa.ForeignKeyConstraint(["concept_id"], ["concepts.id"], name=op.f("fk_facts_concept_id_concepts")),
        sa.ForeignKeyConstraint(["pair_id"], ["facts.id"], name=op.f("fk_facts_pair_id_facts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_facts")),
    )
    op.create_index(op.f("ix_facts_user_id"), "facts", ["user_id"])
    op.create_index(op.f("ix_facts_course_id"), "facts", ["course_id"])
    op.create_index("ix_facts_user_due", "facts", ["user_id", "due_on"])

    op.create_table(
        "fact_answers",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("fact_id", UUID, nullable=False),
        sa.Column("client_request_id", UUID, nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("answer_text", sa.String(300), nullable=False),
        sa.Column("result", sa.String(10), nullable=True),
        sa.Column("decision", sa.String(10), nullable=True),
        sa.Column("passed", sa.Boolean(), nullable=True),
        sa.Column("counted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("answer_seconds", sa.SmallInteger(), nullable=True),
        sa.Column("check_version", sa.String(30), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("mode IN ('typed','shown')", name=op.f("ck_fact_answers_mode")),
        sa.CheckConstraint("result IS NULL OR result IN ('right','wrong','close')", name=op.f("ck_fact_answers_result")),
        sa.CheckConstraint("decision IS NULL OR decision IN ('right','wrong')", name=op.f("ck_fact_answers_decision")),
        sa.CheckConstraint(
            "answer_seconds IS NULL OR answer_seconds BETWEEN 1 AND 3600", name=op.f("ck_fact_answers_answer_seconds")
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_fact_answers_user_id_users")),
        sa.ForeignKeyConstraint(["fact_id"], ["facts.id"], name=op.f("fk_fact_answers_fact_id_facts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fact_answers")),
        sa.UniqueConstraint("user_id", "client_request_id", name="uq_fact_answers_user_client_request"),
    )
    op.create_index(op.f("ix_fact_answers_user_id"), "fact_answers", ["user_id"])
    op.create_index(op.f("ix_fact_answers_fact_id"), "fact_answers", ["fact_id"])

    op.add_column("courses", sa.Column("facts_new_per_day", sa.SmallInteger(), server_default="15", nullable=False))
    op.add_column("courses", sa.Column("facts_boost_per_day", sa.SmallInteger(), nullable=True))
    op.add_column("courses", sa.Column("facts_boost_until", sa.Date(), nullable=True))
    op.create_check_constraint(
        op.f("ck_courses_facts_new_per_day"),
        "courses",
        "facts_new_per_day BETWEEN 1 AND 100 AND (facts_boost_per_day IS NULL OR facts_boost_per_day BETWEEN 1 AND 100)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_courses_facts_new_per_day"), "courses", type_="check")
    op.drop_column("courses", "facts_boost_until")
    op.drop_column("courses", "facts_boost_per_day")
    op.drop_column("courses", "facts_new_per_day")
    op.drop_index(op.f("ix_fact_answers_fact_id"), table_name="fact_answers")
    op.drop_index(op.f("ix_fact_answers_user_id"), table_name="fact_answers")
    op.drop_table("fact_answers")
    op.drop_index("ix_facts_user_due", table_name="facts")
    op.drop_index(op.f("ix_facts_course_id"), table_name="facts")
    op.drop_index(op.f("ix_facts_user_id"), table_name="facts")
    op.drop_table("facts")
