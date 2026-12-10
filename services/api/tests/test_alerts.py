"""Alerts to the operator's phone (services/alerts.py, 2026-12-08): the address is a secret, never shown again and
never audited; each kind at most once an hour; an alert never names a learner or a course; sending never breaks the
work that sends it."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api import backup, clock
from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent
from recallspring_api.services import alerts

from .conftest import Api, FrozenClock, make_user

TOPIC = "https://ntfy.example.org/rs-7f3a9c2e"


class Phone(list[dict[str, Any]]):
    """What reached the address; it answers ``status``."""

    status = 200


@pytest.fixture
def phone(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Phone:
    monkeypatch.setattr(settings, "secrets_dir", tmp_path / "secrets")
    monkeypatch.setattr(settings, "run_dir", tmp_path / "run")
    got = Phone()

    def handle(request: httpx.Request) -> httpx.Response:
        got.append({"url": str(request.url), "body": request.content.decode(), "title": request.headers.get("Title")})
        return httpx.Response(got.status)

    monkeypatch.setattr(alerts, "TRANSPORT", httpx.MockTransport(handle))
    return got


def _set(api: Api, **body: Any) -> Any:
    return api.put("/server/alerts", body)


def test_the_address_is_kept_secret_and_checked(owner_api: Api, phone: Phone, settings: Any) -> None:
    assert owner_api.get("/server/alerts").json()["set"] is False
    for bad, code in (
        ("http://ntfy.example.org/t", "alert_url_invalid"),
        ("https://user:pw@ntfy.example.org/t", "alert_url_invalid"),
        ("https://localhost/t", "alert_url_private"),
        ("https://10.0.0.5/t", "alert_url_private"),
    ):
        r = _set(owner_api, url=bad)
        assert r.status_code == 422 and r.json()["code"] == code, bad

    r = _set(owner_api, url=TOPIC)
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["set"] is True and view["ends_with"] == "9c2e"
    assert TOPIC not in r.text and TOPIC not in owner_api.get("/server/alerts").text
    stored = Path(settings.secrets_dir) / "alerts.json"
    assert json.loads(stored.read_text(encoding="utf-8"))["url"] == TOPIC
    on = {k["kind"]: k["on"] for k in view["kinds"]}
    assert on == {
        "restore_request": True,
        "backup": True,
        "disk": True,
        "transcriber": False,
        "offsite": True,
        "unknown_app": True,
    }

    assert _set(owner_api, on={"disk": False}).json()["kinds"][2]["on"] is False
    assert _set(owner_api, on={"nope": True}).status_code == 422
    with new_session() as db:
        audits = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "alerts.changed")))
    assert [a.details["address"] for a in audits] == ["replaced", "kept"]
    assert all(TOPIC not in json.dumps(a.details) for a in audits)

    assert _set(owner_api, remove=True).json()["set"] is False
    assert owner_api.post("/server/alerts/test").json()["code"] == "alerts_not_set"


def test_only_the_operator_sets_alerts(owner_api: Api, phone: Phone) -> None:
    make_user("marko")
    api = Api(TestClient(create_app()))
    assert api.login("marko").status_code == 200
    assert api.get("/server/alerts").status_code == 403
    assert _set(api, url=TOPIC).status_code == 403
    assert api.post("/server/alerts/test").status_code == 403


def test_a_test_alert_and_a_restore_request_reach_the_phone(owner_api: Api, phone: Phone, frozen: FrozenClock) -> None:
    _set(owner_api, url=TOPIC)
    assert owner_api.post("/server/alerts/test").status_code == 200
    assert phone[-1] == {"url": TOPIC, "body": alerts.TEST_MESSAGE, "title": "RecallSpring"}

    make_user("marko")
    api = Api(TestClient(create_app()))
    api.login("marko")
    asked = {"scope": "course", "course_name": "Secret Biology", "note": "my private note"}
    assert api.post("/settings/restore-requests", asked).status_code == 201
    assert phone[-1]["body"] == "New restore request. Open Settings › Server."
    assert all("marko" not in p["body"] and "Secret" not in p["body"] for p in phone)

    rid = api.get("/settings/restore-requests").json()["open"]["id"]
    api.post(f"/settings/restore-requests/{rid}/withdraw")
    api.post("/settings/restore-requests", asked)
    assert len(phone) == 2  # the same kind again within the hour: not sent
    frozen.advance(minutes=61)
    assert alerts.send("restore_request") is True and len(phone) == 3

    phone.status = 500
    frozen.advance(hours=2)
    assert alerts.send("restore_request") is False  # logged, never raised
    r = owner_api.post("/server/alerts/test")
    assert r.status_code == 502 and r.json()["code"] == "alert_not_delivered"


def test_the_worker_checks_backups_disk_and_the_transcriber(
    owner_api: Api, phone: Phone, frozen: FrozenClock, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert alerts.check_all() == {}  # not set up: nothing is checked or sent
    _set(owner_api, url=TOPIC)
    monkeypatch.setattr(settings, "backup_enabled", True)
    monkeypatch.setattr(settings, "alert_disk_gb", 0.0)

    status: dict[str, Any] = {}
    monkeypatch.setattr(backup, "read_status", lambda: status)
    assert alerts.check_all() == {}  # no backup yet: nothing to say

    now = clock.now()
    status.update(last_success_at=(now - timedelta(days=1)).isoformat())
    assert alerts.check_all() == {}
    status.update(last_error={"at": now.isoformat(), "message": "pg_dump failed"})
    assert alerts.check_all() == {"backup": True}
    assert phone[-1]["body"] == "Last night's backup failed. Open Settings › Data & backups."

    frozen.advance(days=3)
    status.pop("last_error")
    assert alerts.check_all() == {"backup": True}
    assert phone[-1]["body"].startswith("No backup was made for 2 days")

    monkeypatch.setattr(settings, "alert_disk_gb", 10.0**9)  # more than any disk
    frozen.advance(hours=2)
    sent = alerts.check_all()
    assert sent["disk"] is True and phone[-1]["body"].startswith("Disk space is low:")
