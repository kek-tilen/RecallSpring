"""The operator role (ADR-016 §1, 2026-12-06): the first account operates the server, later accounts are learners;
what belongs to the whole server is the operator's only; a suspended account is refused everywhere."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api import cloud_folder
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import User

from .conftest import Api, ConnectorApi, make_user


def _learner(name: str = "learner") -> tuple[TestClient, Api]:
    make_user(name)
    client = TestClient(create_app())
    api = Api(client)
    assert api.login(name).status_code == 200
    return client, api


def test_the_first_account_operates_and_later_ones_learn(owner_api: Api) -> None:
    assert owner_api.get("/auth/session").json()["user"]["operator"] is True
    client, learner = _learner()
    with client:
        assert learner.get("/auth/session").json()["user"]["operator"] is False
    with new_session() as db:
        roles = dict(db.execute(select(User.username, User.role)).all())
    assert roles == {"owner": "operator", "learner": "learner"}


def test_server_wide_things_are_the_operators(owner_api: Api) -> None:
    assert owner_api.get("/settings/backup").status_code == 200
    client, learner = _learner()
    with client:
        for path in ("/settings/backup", "/transcriber/nodes"):
            r = learner.get(path)
            assert r.status_code == 403 and r.json()["code"] == "operator_only", path
        backup_now = learner.post("/settings/backup")
        assert backup_now.status_code == 403 and backup_now.json()["code"] == "operator_only"
        kinds = [i["kind"] for i in learner.get("/dashboard").json()["attention"]]
        assert "backup" not in kinds  # the server's backups are not a learner's to look after
    if get_settings().backup_enabled:  # no backup yet in a test: the operator is told
        assert "backup" in [i["kind"] for i in owner_api.get("/dashboard").json()["attention"]]


def test_a_suspended_account_is_refused_everywhere(owner_api: Api, conn: ConnectorApi) -> None:
    assert conn.get("/hello").status_code == 200
    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "owner"))
        assert owner is not None
        owner.suspended_at = datetime.now(UTC)
        db.commit()
    for r in (owner_api.get("/auth/session"), conn.get("/hello"), owner_api.login("owner")):
        assert r.status_code == 403 and r.json()["code"] == "account_suspended"
    wrong = owner_api.client.post("/api/v1/auth/login", json={"username": "owner", "password": "not-the-password"})
    assert wrong.status_code == 401  # the password is checked first: suspension is not told to strangers


def test_no_synced_folder_of_everyones_material_in_cloud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(cloud_folder, "from_web", lambda: False)
    monkeypatch.setattr(settings, "drive_folder_dir", str(tmp_path))
    assert cloud_folder.drive_base() == tmp_path
    monkeypatch.setattr(settings, "deployment", "cloud")
    assert cloud_folder.drive_base() is None
