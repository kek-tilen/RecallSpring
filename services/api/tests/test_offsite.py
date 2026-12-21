"""The weekly off-site copy to Azure Blob (offsite.py, 2026-12-08): an add-only key for one container, self-contained
weekly copies that restore on their own, retries, the key's end (warned, then paused), alerts once per event, and the
key itself never shown, logged or audited."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from recallspring_api import backup, offsite
from recallspring_api.cli import main as cli
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, Course
from recallspring_api.services import alerts, removed
from recallspring_api.services import learner_restore as lr

from .conftest import Api, FrozenClock, make_user
from .fake_azure import SIG, FakeAzure, sas
from .test_alerts import Phone, phone  # noqa: F401 - the fixture
from .test_backup import needs_pg_dump
from .test_backup_encryption import _turn_on, backups  # noqa: F401 - the fixture


@pytest.fixture
def azure(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeAzure]:
    fake = FakeAzure()
    monkeypatch.setattr(offsite, "_transport", fake.transport())
    monkeypatch.setattr(offsite, "_spawn", lambda f: f())  # Copy now runs at once
    yield fake
    offsite._key_path().unlink(missing_ok=True)


def _secret_free(text_: str) -> None:
    assert SIG not in text_ and "sig=" not in text_


# ---------------------------------------------------------------- the key


@pytest.mark.parametrize(
    ("url", "code"),
    [
        (sas().replace("https://", "http://"), "key_invalid"),
        (sas().replace(".blob.core.windows.net", ".blob.example.org"), "key_invalid"),
        (sas().replace("&sr=c", "&sr=b"), "key_not_container"),
        (sas().replace("&sr=c", "&ss=b&srt=co"), "key_not_container"),
        (sas().replace("/recallspring-offsite?", "/recallspring-offsite/one-file.txt?"), "key_not_container"),
        (sas(permissions="c"), "key_permissions"),
        (sas(permissions="racwdl"), "key_too_strong"),
        (sas(permissions="cwl"), "key_too_strong"),
        (sas().replace("spr=https", "spr=https,http"), "key_invalid"),
        (sas(expires="2026-11-20T00:00:00Z"), "key_ending"),
        (sas().replace(f"&sig={SIG}", ""), "key_invalid"),
        ("not a url", "key_invalid"),
    ],
)
def test_only_an_add_only_key_for_one_container_is_taken(url: str, code: str, frozen: FrozenClock) -> None:
    with pytest.raises(offsite.OffsiteError) as exc:
        offsite.parse_key(url)
    assert exc.value.code == code
    _secret_free(exc.value.message)


def test_a_good_key_says_what_it_can_and_until_when(frozen: FrozenClock) -> None:
    key = offsite.parse_key(sas(expires="2027-09-30"))
    assert key.public() == {
        "account": "rsbackuptest",
        "container": "recallspring-offsite",
        "permissions": "cl",
        "expires_at": "2027-09-30T23:59:59+00:00",
    }
    too_strong = pytest.raises(offsite.OffsiteError)
    with too_strong as exc:
        offsite.parse_key(sas(permissions="cld"))
    assert "Delete" in exc.value.message and "Create and List" in exc.value.message


# ---------------------------------------------------------------- set up, copy, restore


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_setting_up_checks_the_key_and_the_first_copy_is_complete(
    owner_api: Api, azure: FakeAzure, frozen: FrozenClock, settings: Any
) -> None:
    owner_api.course_with_question()
    no_key = owner_api.put("/settings/backup/offsite", {"url": sas()})
    assert no_key.status_code == 409 and no_key.json()["code"] == "offsite_needs_encryption"
    _turn_on(owner_api)
    assert backup.run("cli")["last"]["encrypted"]

    checked = owner_api.post("/settings/backup/offsite/check", {"url": sas()})
    assert checked.status_code == 200, checked.text
    assert checked.json()["test_file"] in azure.names("check/")
    _secret_free(checked.text)
    strong = owner_api.post("/settings/backup/offsite/check", {"url": sas(permissions="racwdl")})
    assert strong.status_code == 422 and strong.json()["code"] == "offsite_key_too_strong"

    r = owner_api.put("/settings/backup/offsite", {"url": sas()})
    assert r.status_code == 200, r.text
    _secret_free(r.text)
    view = owner_api.get("/settings/backup").json()["offsite"]
    _secret_free(json.dumps(view))
    assert view["state"] == "ok" and view["account"] == "rsbackuptest" and view["files"] >= 4
    snap = view["last_snapshot"]
    prefix = f"weekly/{snap}/"
    names = azure.names(prefix)
    assert f"{prefix}snapshots/{snap}/db.dump.age" in names and f"{prefix}snapshots/{snap}/secret.json.age" in names
    manifest = json.loads(azure.blobs[f"{prefix}snapshots/{snap}/manifest.json"])
    assert sorted(f"{prefix}sealed/{n}" for n in manifest["files"]["sealed"]) == azure.names(f"{prefix}sealed/")
    puts = [n for m, n in azure.log if m in ("PUT blocklist", "PUT") and n.startswith(prefix)]
    assert puts[-1].endswith("manifest.json")  # last: a copy with its manifest is complete
    local = backup.backup_root() / "snapshots" / snap / "db.dump.age"
    assert azure.blobs[f"{prefix}snapshots/{snap}/db.dump.age"] == local.read_bytes()

    with new_session() as db:
        audits = list(db.scalars(select(AuditEvent).where(AuditEvent.action.like("backup.offsite%"))))
        stored = db.execute(text("SELECT coalesce(string_agg(response_body::text, ''), '') FROM idempotency_records"))
        _secret_free(stored.scalar_one())
    assert [a.action for a in audits] == ["backup.offsite_on"]
    _secret_free(json.dumps([a.details for a in audits]))
    if os.name == "nt":
        assert SIG not in offsite._key_path().read_bytes().decode("latin-1")  # sealed on disk (DPAPI)
    else:
        assert offsite._key_path().stat().st_mode & 0o777 == 0o600  # elsewhere readable by its owner only
    assert SIG not in offsite._status_path().read_text(encoding="utf-8")

    again = owner_api.post("/settings/backup/offsite/copy")
    assert again.status_code == 202
    assert [n for m, n in azure.log[len(azure.log) - 2 :] if m.startswith("PUT")] == []  # nothing new to add


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_a_weekly_copy_downloaded_from_azure_restores_a_learner(
    owner_api: Api, azure: FakeAzure, frozen: FrozenClock, tmp_path: Path, capsys: Any, monkeypatch: Any
) -> None:
    key = _turn_on(owner_api)
    make_user("marko")
    api = Api(TestClient(create_app()))
    assert api.login("marko").status_code == 200
    course = api.course_with_question()["course_id"]
    snap = backup.run("cli")["last"]["snapshot"]
    offsite.set_key(sas())
    assert offsite.copy("manual")["state"] == "ok"

    r = api.client.request(
        "DELETE", f"/api/v1/courses/{course}", json={"confirm_title": "Biology 101"}, headers=api.headers()
    )
    assert r.status_code == 200
    frozen.advance(days=31)
    from recallspring_api.services import purge

    purge.run_due()
    request = api.post("/settings/restore-requests", {"scope": "course", "course_name": "Biology 101"}).json()
    folder = tmp_path / "downloaded"
    azure.download(f"weekly/{snap}/", folder)  # what azcopy brings home
    assert [p.name for p in lr.snapshots_in(folder)] == [snap]

    class Stdin:
        def read(self, n: int = -1) -> str:
            return key["identity"]

    monkeypatch.setattr("sys.stdin", Stdin())
    args = ["restore-learner", "--request", request["open"]["id"][:8], "--backups", str(folder), "--from", snap]
    assert cli([*args, "--apply", "--identity", "-"]) == 0
    assert "Restored." in capsys.readouterr().out
    with new_session() as db:
        assert db.scalar(select(Course.title)) == "Biology 101"


# ---------------------------------------------------------------- when, and when it fails


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_one_copy_a_week_after_the_sunday_backup(owner_api: Api, azure: FakeAzure, frozen: FrozenClock) -> None:
    _turn_on(owner_api)
    backup.run("cli")  # Thursday 19 Nov
    offsite.set_key(sas())
    assert offsite.copy("manual")["state"] == "ok"
    assert offsite.due() is False  # this week's copy is made

    frozen.set(datetime(2026, 11, 22, 3, 30, tzinfo=UTC))  # Sunday 04:30 in Ljubljana
    assert offsite.due() is False  # no backup since Sunday 00:00 yet
    backup.run("cli")
    assert offsite.due() is True
    assert offsite.copy_if_due() is True
    assert offsite.due() is False
    st = offsite.read_status()
    assert len(st["copies"]) == 2 and st["last_snapshot"].startswith("20261122")
    assert offsite.view()["next_copy_at"].startswith("2026-11-29")


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_a_failed_copy_waits_then_goes_on_where_it_stopped(
    owner_api: Api, azure: FakeAzure, frozen: FrozenClock
) -> None:
    owner_api.course_with_question()
    _turn_on(owner_api)
    backup.run("cli")
    offsite.set_key(sas())
    sealed_count = len(backup._manifest(backup.snapshots()[-1])["files"]["sealed"])
    assert sealed_count >= 1
    azure.fail_after = sealed_count  # the sealed files go in, then the dump fails
    st = offsite.copy("scheduled")
    assert st["state"] == "failing" and st["error"]["code"] == "unreachable"
    assert offsite.due() is False  # waits 15 minutes
    committed = azure.names("weekly/")
    assert len(committed) == sealed_count
    azure.fail_after = 0
    offsite.copy("scheduled")  # fails again: audited once only
    with new_session() as db:
        failed = db.scalars(select(AuditEvent.action).where(AuditEvent.action == "backup.offsite_failed")).all()
    assert failed == ["backup.offsite_failed"]

    frozen.advance(hours=2)
    before = len(azure.log)
    assert offsite.copy("scheduled")["state"] == "ok"
    again = {n for m, n in azure.log[before:] if m == "PUT blocklist"}
    assert not again & set(committed)  # what was in Azure already was not sent again

    azure.damage_next = 1
    frozen.advance(days=7)
    backup.run("cli")
    st = offsite.copy("manual")
    assert st["state"] == "failing" and st["error"]["code"] == "damaged"


@needs_pg_dump
@pytest.mark.usefixtures("backups")
def test_a_withdrawn_key_is_said_plainly(owner_api: Api, azure: FakeAzure, frozen: FrozenClock) -> None:
    _turn_on(owner_api)
    backup.run("cli")
    offsite.set_key(sas())
    azure.deny = True
    st = offsite.copy("manual")
    assert st["state"] == "failing" and st["error"]["code"] == "denied"
    assert "Paste a new one" in st["error"]["message"]
    frozen.advance(days=2)
    item = offsite.attention_item()
    assert item is not None and item["title"] == "Off-site copy is failing"


# ---------------------------------------------------------------- the key's end, alerts


@pytest.mark.usefixtures("backups")
def test_the_key_end_is_warned_then_the_copy_pauses(
    owner_api: Api,
    azure: FakeAzure,
    frozen: FrozenClock,
    phone: Phone,  # noqa: F811 - the fixture
    settings: Any,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(settings, "alert_disk_gb", 0)  # a nearly full test disk must not answer first
    monkeypatch.setattr(backup, "encryption", lambda: {"key_id": "k", "key_created_at": "2026-11-01T00:00:00Z"})
    offsite.set_key(sas(expires="2027-01-31T00:00:00Z"))  # 72 days from 19 Nov
    assert owner_api.put("/server/alerts", {"url": "https://ntfy.example.org/rs-topic"}).status_code == 200
    assert offsite.alert_messages() == [] and offsite.attention_item() is None

    sent = []
    for day, expected in ((13, "ends-60"), (14, None), (44, "ends-30"), (68, "ends-7")):
        frozen.set(datetime(2026, 11, 19, 16, tzinfo=UTC) + timedelta(days=day))
        alerts.check_all()
        sent.append(phone[-1]["body"] if phone else None)
        if expected:
            assert any(e.startswith(expected) for e in offsite.read_status()["alerted"]), day
    assert "ends in 59 days" in sent[0] and sent[1] == sent[0]  # once, not every round
    assert "ends in 28 days" in sent[2] and "ends in 4 days" in sent[3]
    assert all("rsbackuptest" not in p["body"] and SIG not in p["body"] for p in phone)
    item = offsite.attention_item()
    assert item is not None and item["title"] == "Off-site copy key ends in 4 days"

    frozen.set(datetime(2027, 2, 1, tzinfo=UTC))
    assert offsite.view()["state"] == "paused" and offsite.due() is False
    item = offsite.attention_item()
    assert item is not None and item["title"] == "Off-site copy paused"
    r = owner_api.post("/settings/backup/offsite/copy")
    assert r.status_code == 409 and r.json()["code"] == "offsite_paused"
    alerts.check_all()
    assert phone[-1]["body"].startswith("The off-site copy is paused")
    n = len(phone)
    frozen.advance(hours=3)
    alerts.check_all()
    assert len(phone) == n  # paused: said once

    assert owner_api.put("/settings/backup/offsite", {"url": sas(expires="2028-01-31T00:00:00Z")}).status_code == 200
    view = owner_api.get("/settings/backup").json()["offsite"]
    assert view["state"] != "paused" and view["expires_at"].startswith("2028-01-31")
    with new_session() as db:
        actions = db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("backup.offsite%"))).all()
    assert "backup.offsite_key_replaced" in actions


def test_only_the_operator_reaches_it(owner_api: Api, azure: FakeAzure) -> None:
    make_user("marko")
    api = Api(TestClient(create_app()))
    assert api.login("marko").status_code == 200
    assert api.post("/settings/backup/offsite/check", {"url": sas()}).status_code == 403
    assert api.put("/settings/backup/offsite", {"url": sas()}).status_code == 403
    assert api.post("/settings/backup/offsite/copy").status_code == 403
    assert api.post("/settings/backup/offsite/stop").status_code == 403
    assert azure.log == []


@pytest.mark.usefixtures("backups")
def test_stop_forgets_the_key_and_the_removed_list_covers_azure(
    owner_api: Api, azure: FakeAzure, frozen: FrozenClock, monkeypatch: Any
) -> None:
    monkeypatch.setattr(backup, "encryption", lambda: {"key_id": "k", "key_created_at": "2026-11-01T00:00:00Z"})
    monkeypatch.setattr(backup, "retention_days", lambda: 14)
    assert removed.keep_days() == 14 + removed.KEEP_EXTRA_DAYS
    offsite.set_key(sas())
    assert removed.keep_days() == offsite.KEEP_DAYS + offsite.SOFT_DELETE_DAYS + removed.KEEP_EXTRA_DAYS
    assert owner_api.post("/settings/backup/offsite/stop").status_code == 200
    assert offsite.stored() is None and not offsite._key_path().exists()
    assert owner_api.get("/settings/backup").json()["offsite"]["state"] == "off"
    with new_session() as db:
        actions = db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("backup.offsite%"))).all()
    assert actions == ["backup.offsite_on", "backup.offsite_off"]


@pytest.mark.usefixtures("backups")
def test_the_command_takes_the_key_on_stdin_only(
    owner_api: Api, azure: FakeAzure, frozen: FrozenClock, capsys: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(backup, "encryption", lambda: {"key_id": "k", "key_created_at": "2026-11-01T00:00:00Z"})
    assert cli(["offsite", "set", "--sas", sas()]) == 2  # never on the command line
    assert offsite.stored() is None
    capsys.readouterr()

    class Stdin:
        def read(self, n: int = -1) -> str:
            return sas() + "\n"

    monkeypatch.setattr("sys.stdin", Stdin())
    assert cli(["offsite", "set", "--sas", "-"]) == 0  # saved; no encrypted backup to copy yet is not a failure
    captured = capsys.readouterr()
    assert "Saved." in captured.out and "Nothing to copy yet" in captured.out and captured.err == ""
    assert cli(["offsite"]) == 0
    out = capsys.readouterr().out
    assert "rsbackuptest/recallspring-offsite" in out and "2027-09-30" in out
    _secret_free(out)


@pytest.mark.usefixtures("backups")
def test_no_encrypted_backup_yet_is_waiting_not_a_failure(
    owner_api: Api,
    azure: FakeAzure,
    frozen: FrozenClock,
    phone: Phone,  # noqa: F811 - the fixture
    settings: Any,
    monkeypatch: Any,
) -> None:
    # Encryption just turned on: every backup so far is unencrypted, so there is nothing to copy yet.
    monkeypatch.setattr(settings, "alert_disk_gb", 0)
    monkeypatch.setattr(backup, "encryption", lambda: {"key_id": "k", "key_created_at": "2026-11-01T00:00:00Z"})
    assert owner_api.put("/server/alerts", {"url": "https://ntfy.example.org/rs-topic"}).status_code == 200
    assert owner_api.put("/settings/backup/offsite", {"url": sas()}).status_code == 200
    assert owner_api.post("/settings/backup/offsite/copy").status_code == 202

    view = owner_api.get("/settings/backup").json()["offsite"]
    assert view["state"] == "waiting" and view["waiting_for"] == "backup" and view["error"] is None
    assert view["next_try_at"] is None and offsite.due() is False
    alerts.check_all()
    assert phone == [] and offsite.attention_item() is None
    with new_session() as db:
        actions = db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("backup.offsite%"))).all()
    assert "backup.offsite_failed" not in actions

    # A status written as a failure by an earlier version reads as waiting too.
    offsite._update_status(
        state="failing",
        error={"code": "no_backup", "message": "There is no encrypted backup to copy yet.", "at": None},
        failures=1,
        failing_since=frozen().isoformat(),
        waiting_for=None,
    )
    assert offsite.view()["state"] == "waiting" and offsite.view()["waiting_for"] == "backup"
    alerts.check_all()
    assert phone == []

    # The first encrypted backup arrives: the worker copies it and waiting ends.
    snap = backup.backup_root() / "snapshots" / frozen().strftime(backup.STAMP)
    monkeypatch.setattr(offsite, "_encrypted_snapshots", lambda: [snap])
    assert offsite.due() is True
