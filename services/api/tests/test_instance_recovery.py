"""A real older dump must be sanitized before a recovered instance can run."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, select
from sqlalchemy.orm import Session

from recallspring_api import backup, clock, main
from recallspring_api.db import get_db, new_session
from recallspring_api.models import (
    ConnectorToken,
    Course,
    OAuthClient,
    OAuthGrant,
    OAuthRequest,
    OAuthToken,
    Source,
    User,
)
from recallspring_api.security import find_active_session, sha256_hex
from recallspring_api.services import oauth, recovery, removed

from .conftest import PASSWORD, Api, FrozenClock
from .test_backup import _databases, _drop, backups, needs_pg_dump  # noqa: F401 - shared backup fixture
from .test_purge import _confirm, _course, _delete_course, _learner, _upload

DESTINATION = "recallspring_test_instance_recovery"


@needs_pg_dump
@pytest.mark.usefixtures("backups")
@pytest.mark.parametrize("encrypted", [False, True])
def test_recovery_keeps_confirmed_deletions_and_revocations(
    owner_api: Api, frozen: FrozenClock, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encrypted: bool
) -> None:
    monkeypatch.setattr(settings, "remote_url", "https://study.example.org")
    monkeypatch.setattr(settings, "remote_from_internet", True)
    learner, learner_user = _learner()
    _upload(learner, _course(learner), "learner.md")
    doomed = _course(owner_api, "Permanently removed")
    _upload(owner_api, doomed, "deleted.md", b"# A file to be permanently removed")
    kept = _course(owner_api, "Keep this")
    _upload(owner_api, kept, "kept.md", b"# A separate file to keep")
    session_token = owner_api.client.cookies["rs_session"]
    connector = owner_api.post("/settings/connector/tokens", {"label": "Claude"}).json()
    with new_session() as db:
        owner_id = db.scalar(select(User.id).where(User.username == "owner"))
        app = OAuthClient(client_id="preview-app", kind="registered", client_name="Preview", redirect_uris=[])
        db.add(app)
        db.flush()
        grant = OAuthGrant(
            user_id=owner_id,
            client_row_id=app.id,
            assistant="claude",
            client_name="Preview",
            return_host="claude.ai",
            resource="https://study.example.org/mcp",
            scope="connector",
        )
        db.add(grant)
        db.flush()
        for kind in ("access", "refresh"):
            db.add(
                OAuthToken(
                    grant_id=grant.id,
                    kind=kind,
                    token_hash=sha256_hex(f"rso_sample_{kind}"),
                    expires_at=clock.now() + timedelta(days=1),
                )
            )
        grant_id = grant.id
        blob_keys = dict(db.execute(select(Source.filename, Source.storage_key)).all())
        db.commit()
        assert oauth.check_access(db, "rso_sample_access") is not None
    key_file = None
    if encrypted:
        monkeypatch.setattr(settings, "backup_settings_from_web", True)
        monkeypatch.setattr(settings, "backup_settings_file", tmp_path / "synthetic-backup-settings.json")
        key = backup.new_key()
        backup.set_encryption(key["recipient"])
        key_file = tmp_path / "synthetic-identity.txt"
        key_file.write_text(key["identity"], encoding="utf-8")
    backup.run("cli")
    frozen.advance(hours=1)

    _delete_course(owner_api, doomed, "Permanently removed")
    assert (
        owner_api.post(
            "/deleted/purge",
            {
                "confirm": "delete",
                "items": [{"type": "course", "id": doomed}],
            },
        ).status_code
        == 200
    )
    _confirm(learner)
    assert learner.post("/settings/account/delete", {"username": learner_user.username}).status_code == 204
    # Recovery must work even when the worker never got to physically purge this account.
    with new_session() as db:
        assert db.get(User, learner_user.id).deleted_at is not None
        assert oauth.end_grant(db, grant_id, "disconnected", None)
        db.commit()
    assert owner_api.post(f"/settings/connector/tokens/{connector['id']}/revoke").status_code == 200
    assert owner_api.post("/auth/logout").status_code == 204

    target = tmp_path / "recovered-files"
    engine = create_engine(make_url(settings.database_url).set(database=DESTINATION))
    try:
        journal_copy = tmp_path / "recovery-journal.jsonl"
        journal_copy.write_bytes(settings.removed_list_file.read_bytes())
        result = backup.restore("latest", DESTINATION, target, key_file=key_file, removed_list=journal_copy)
        assert result["encrypted"] is encrypted
        assert result["purged_rows"] >= 4
        assert result["files"] == result["files_expected"] == 1
        assert (target / blob_keys["kept.md"]).is_file()
        assert not (target / blob_keys["deleted.md"]).exists()
        assert not (target / blob_keys["learner.md"]).exists()
        with Session(engine) as db:
            assert db.scalars(select(Course.title)).all() == ["Keep this"]
            assert db.get(User, learner_user.id) is None
            assert find_active_session(db, session_token) is None
            assert oauth.check_access(db, "rso_sample_access") is None
            assert db.scalars(select(OAuthToken)).all() == []
            assert db.scalars(select(OAuthRequest)).all() == []
            assert db.scalars(select(ConnectorToken)).all() == []

        evidence = settings.removed_list_file.read_bytes()
        settings.removed_list_file.unlink()
        with pytest.raises(backup.BackupError, match="deletion journal is required"):
            recovery.activate(engine)
        settings.removed_list_file.write_bytes(evidence + b"\n")
        with pytest.raises(backup.BackupError, match="journal has changed"):
            recovery.activate(engine)
        settings.removed_list_file.write_bytes(evidence)

        def restored_session():
            with Session(engine) as db:
                yield db

        monkeypatch.setattr(main, "get_engine", lambda: engine)
        app = main.create_app()
        app.dependency_overrides[get_db] = restored_session
        with TestClient(app) as restored_api:
            restored_api.cookies.set("rs_session", session_token)
            assert restored_api.get("/api/v1/auth/session").status_code == 401
            for old_token in (connector["token"], "rso_sample_access"):
                result = restored_api.get("/api/v1/connector/hello", headers={"Authorization": f"Bearer {old_token}"})
                assert result.status_code == 401
            restored_api.cookies.clear()
            signed_in = restored_api.post("/api/v1/auth/login", json={"username": "owner", "password": PASSWORD})
            assert signed_in.status_code == 200
            assert restored_api.get("/api/v1/auth/session").status_code == 200
        recovery.activate(engine)  # ordinary restarts do not depend on the recovery marker
    finally:
        engine.dispose()
        _drop(DESTINATION)


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_recovery_refuses_missing_corrupt_or_incomplete_deletion_history(
    owner_api: Api, frozen: FrozenClock, settings: Any
) -> None:
    _course(owner_api)
    backup.run("cli")
    journal = settings.removed_list_file
    journal.unlink()
    for contents, code in (
        (None, "removal_history_unavailable"),
        ("", "removal_history_invalid"),
        ("not json\n", "removal_history_invalid"),
        (f'{{"history_after":"{(clock.now() + timedelta(seconds=1)).isoformat()}"}}\n', "removal_history_too_recent"),
    ):
        if contents is not None:
            journal.write_text(contents, encoding="utf-8")
        with pytest.raises(backup.BackupError) as exc:
            backup.restore("latest", DESTINATION)
        assert exc.value.code == code
        assert DESTINATION not in _databases()

    journal.unlink()
    frozen.advance(seconds=1)
    with new_session() as db:
        course_id = db.scalar(select(Course.id))
    removed.record("delete_now", "courses", [(course_id, None)])
    with pytest.raises(backup.BackupError) as exc:
        backup.restore("latest", DESTINATION)
    assert exc.value.code == "removal_history_too_recent"
    assert DESTINATION not in _databases()


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_each_backup_keeps_a_copy_of_the_deletion_journal_for_a_lost_disk(
    owner_api: Api, frozen: FrozenClock, settings: Any, tmp_path: Path
) -> None:
    """2026-12-17: the journal sits with the data; a copy next to the backups lets a lost data disk be recovered."""
    _course(owner_api, "Keep this")
    doomed = _course(owner_api, "Removed before the backup")
    _delete_course(owner_api, doomed, "Removed before the backup")
    assert (
        owner_api.post(
            "/deleted/purge",
            {
                "confirm": "delete",
                "items": [{"type": "course", "id": doomed}],
            },
        ).status_code
        == 200
    )
    frozen.advance(seconds=1)
    status = backup.run("cli")
    copy = settings.backup_dir / backup.JOURNAL_COPY
    assert copy.read_bytes() == settings.removed_list_file.read_bytes()
    assert status["last"]["journal_copied"] is True

    settings.removed_list_file.unlink()  # the data disk, and the journal on it, are gone
    with pytest.raises(backup.BackupError, match="copy kept with the backups"):
        backup.restore("latest", DESTINATION)
    try:
        result = backup.restore("latest", DESTINATION, tmp_path / "files", removed_list=copy)
        assert result["database"] == DESTINATION
        engine = create_engine(make_url(settings.database_url).set(database=DESTINATION))
        try:
            with Session(engine) as db:
                assert db.scalars(select(Course.title)).all() == ["Keep this"]
        finally:
            engine.dispose()
    finally:
        _drop(DESTINATION)
