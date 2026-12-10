"""The first steps (/welcome, 2026-12-10; migration 0074): a new account has none done, the web app marks them once."""

from __future__ import annotations

from alembic import command
from sqlalchemy import create_engine, make_url, select, text

from recallspring_api.db import new_session
from recallspring_api.models import AuditEvent

from .conftest import Api, alembic_config, recreate_database


def put(api: Api, body: dict):
    return api.client.put("/api/v1/settings/profile", json=body, headers=api.headers())


def test_a_new_account_has_not_had_its_first_steps_and_marks_them_once(owner_api: Api) -> None:
    assert owner_api.get("/auth/session").json()["user"]["onboarded_at"] is None

    first = put(owner_api, {"onboarded": True})
    assert first.status_code == 200, first.text
    done = first.json()["onboarded_at"]
    assert done is not None
    assert owner_api.get("/auth/session").json()["user"]["onboarded_at"] == done

    again = put(owner_api, {"onboarded": True})  # Guide › Getting started can open them again: the first time stays
    assert again.json()["onboarded_at"] == done
    assert put(owner_api, {"onboarded": False}).status_code == 422  # never marked undone
    assert put(owner_api, {"timezone": "Europe/Ljubljana"}).json()["onboarded_at"] == done  # not sent = unchanged

    with new_session() as db:
        marked = [
            e.details
            for e in db.scalars(select(AuditEvent).where(AuditEvent.action == "profile.changed"))
            if "onboarded" in e.details
        ]
    assert marked == [{"onboarded": True}]


def test_accounts_made_before_0074_count_as_onboarded(migrated_database: str) -> None:
    url = make_url(migrated_database).set(database="recallspring_onboarding_test").render_as_string(hide_password=False)
    recreate_database(url)
    cfg = alembic_config(url)
    command.upgrade(cfg, "0073")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (id, username, password_hash, timezone, created_at, updated_at) "
                "VALUES (gen_random_uuid(), 'earlier', 'x', 'UTC', '2026-12-01T10:00:00Z', now())"
            )
        )
    command.upgrade(cfg, "0074")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT onboarded_at = created_at FROM users")).scalar() is True
    command.downgrade(cfg, "0073")
    engine.dispose()
