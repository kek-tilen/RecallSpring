"""The Privacy Notice and the Data Retention & Deletion Policy (recallspring.org/privacy/ and /retention/,
2026-12-08): each server names its operator from its settings, and the worker keeps the policy's limits for sign-in
records and audit entries of no account."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from recallspring_api import clock
from recallspring_api.config import Settings
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, AuthSession
from recallspring_api.services import purge
from recallspring_api.services.events import audit

from .conftest import Api, make_user

# ---------------------------------------------------------------- who runs this server


def test_an_unnamed_server_says_so_to_anyone(client: TestClient) -> None:
    r = client.get("/api/v1/auth/operator")  # not signed in: the join and sign-in pages ask
    assert r.status_code == 200
    assert r.json() == {
        "name": None,
        "contact": None,
        "contact_kind": None,
        "named": False,
        "privacy_url": "https://recallspring.org/privacy/",
        "retention_url": "https://recallspring.org/retention/",
        "terms": None,
    }


@pytest.mark.parametrize(
    ("contact", "kind"), [("privacy@example.org", "email"), ("https://example.org/contact", "web")]
)
def test_the_operator_named_in_the_settings_is_shown(settings: Any, monkeypatch: Any, contact: str, kind: str) -> None:
    monkeypatch.setattr(settings, "operator_name", "Example Study Group")
    monkeypatch.setattr(settings, "operator_contact", contact)
    with TestClient(create_app()) as c:
        body = c.get("/api/v1/auth/operator").json()
    assert body["name"] == "Example Study Group" and body["contact"] == contact
    assert body["contact_kind"] == kind and body["named"] is True


def test_the_settings_refuse_what_cannot_be_a_contact() -> None:
    ok = Settings(operator_name="  Example Study Group ", operator_contact=" privacy@example.org ")
    assert ok.operator_name == "Example Study Group" and ok.operator_contact == "privacy@example.org"
    assert Settings(operator_name="", operator_contact="   ").operator_contact is None  # Compose's empty value
    for bad in ("http://example.org", "javascript:alert(1)", "not a contact", "a@b"):
        with pytest.raises(ValidationError):
            Settings(operator_contact=bad)
    with pytest.raises(ValidationError):
        Settings(operator_name="Line\nbreak")
    with pytest.raises(ValidationError):
        Settings(operator_name="x" * 121)


# ---------------------------------------------------------------- the retention policy


def test_sign_in_records_go_30_days_after_they_ended(owner_api: Api) -> None:
    other = Api(TestClient(create_app()))
    make_user("marko")
    assert other.login("marko").status_code == 200
    now = clock.now()
    with new_session() as db:
        rows = list(db.scalars(select(AuthSession).order_by(AuthSession.created_at)))
        assert len(rows) == 2
        rows[0].expires_at = now - timedelta(days=31)  # expired a month ago
        rows[1].revoked_at = now - timedelta(days=29)  # signed out four weeks ago: still kept
        ids = [r.id for r in rows]
        db.add(
            AuthSession(
                user_id=rows[0].user_id,
                token_hash="a" * 64,
                csrf_hash="b" * 64,
                expires_at=now - timedelta(days=40),
                revoked_at=now - timedelta(days=31),
            )
        )
        db.commit()
    done = purge.run_due()
    assert done["sessions"] == 2
    with new_session() as db:
        assert list(db.scalars(select(AuthSession.id))) == [ids[1]]
    assert purge.run_due()["sessions"] == 0  # safe to run again


def test_audit_entries_of_no_account_go_after_a_year_a_learners_history_stays(owner_api: Api) -> None:
    learner = make_user("marko")
    now = clock.now()
    with new_session() as db:
        audit(db, actor_id=None, action="account.removed", target_type="user")
        audit(db, actor_id=None, action="deleted.expired", target_type="notes", details={"rows": 1})
        audit(db, actor_id=learner.id, action="note.created", target_type="note")
        db.flush()
        rows = list(db.scalars(select(AuditEvent).where(AuditEvent.action.in_(["account.removed", "note.created"]))))
        for row in rows:
            row.occurred_at = now - timedelta(days=366)
        db.commit()
    assert purge.run_due()["audit"] == 1
    with new_session() as db:
        left = set(db.scalars(select(AuditEvent.action)))
    assert "account.removed" not in left  # a year old and of no account
    assert {"deleted.expired", "note.created"} <= left  # newer, or the learner's own History
