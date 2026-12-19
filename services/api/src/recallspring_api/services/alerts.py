"""Alerts to the operator's phone (2026-12-08): a short push when something needs them, through ntfy or any address
that takes a plain-text POST. Operator only (Settings › Server › Alerts).

The address is a secret (anyone who knows an ntfy topic can read it): kept in ``secrets_dir/alerts.json`` (owner-only
file, outside the database and the backups), never shown again (only its last four characters), never in the audit or
a log. An alert never names a learner, a course or anything they wrote, and says where to look. Each kind is sent at
most once an hour (``run_dir/alerts-state.json``), the four about control of an account at most once a minute. Sending
never raises: a failed alert is logged and the work goes on.

Kinds: a learner asks for a restore; a backup failed or none was made for ``alert_backup_days``; less than
``alert_disk_gb`` free where the files are kept; the off-site copy fails, none was made for 9 days, or its key ends
in 60, 30 or 7 days (each once, offsite.py); no transcriber seen for ``alert_transcriber_minutes`` (off by default: a
home computer that transcribes is often off at night); an app RecallSpring does not know signs a learner in (OG6,
2026-12-10: once per return host, so a look-alike of a known assistant is seen at once; block it in Settings ›
Server › Apps that sign in); a sign-in link was made for a learner, or a learner cancelled one (2026-12-18);
taking a learner's second step off was started, or the learner stopped it (second_step_removal.py, 2026-12-18);
e-mail does not go out (mail.py, 2026-12-18).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select, update

from .. import backup, clock
from ..ai.openai_compat import public_host
from ..config import get_settings
from ..db import new_session
from ..errors import ApiError
from ..models import InvitationRequest, TranscriberNode, User
from . import mail, sign_up
from .events import audit
from .invitation_requests import cutoff as invitation_cutoff

log = logging.getLogger(__name__)

KINDS: dict[str, tuple[bool, str, str]] = {  # kind: (on by default, label in Settings, message)
    "restore_request": (True, "A learner asks for a restore", "New restore request. Open Settings › Server."),
    "invitation_request": (
        True,
        "Someone requests a Cloud invitation",
        "New Cloud invitation requests. Open Settings › Server › Invitation requests.",
    ),
    "backup": (True, "A backup fails, or none was made for {backup_days} days", "{backup}"),
    "disk": (True, "Disk space is low (below {disk_gb} GB)", "Disk space is low: {free} free."),
    "offsite": (True, "The off-site copy fails, or its key ends soon", "{offsite}"),
    "unknown_app": (
        True,
        "An app RecallSpring does not know signs a learner in (once per return address)",
        "A learner signed in with an app RecallSpring does not know: “{name}”, returning to {host}. "
        "If you do not trust it, block it in Settings › Server › Apps that sign in.",
    ),
    "sign_in_link": (
        True,
        "A sign-in link is made for a learner (it can set their password)",
        "A sign-in link was made for a learner. Not you? Someone may be using the operator's account: change your "
        "password now in Settings › Account & system › Sign-in (it signs everyone else out).",
    ),
    "sign_in_link_cancelled": (
        True,
        "A learner cancels a sign-in link they did not ask for",
        "A learner cancelled a sign-in link because they did not ask for it. Open Settings › Server.",
    ),
    "second_step_removal": (
        True,
        "Two-step sign-in is being turned off for a learner (it takes 72 hours)",
        "Two-step sign-in is being turned off for a learner. Not you? Someone may be using the operator's account: "
        "change your password now in Settings › Account & system › Sign-in, then take it back in Settings › Server.",
    ),
    "second_step_removal_stopped": (
        True,
        "A learner stops turning off their two-step sign-in",
        "A learner stopped turning off their two-step sign-in. Open Settings › Server.",
    ),
    "sign_up": (
        True,
        "Open sign-up pauses by itself (a limit, the disk, backups or email)",
        "Nobody can sign up right now. {sign_up} Open Settings › Server › Open sign-up.",
    ),
    "mail": (
        True,
        "Email cannot be sent, or the day's limit of messages is reached",
        "{mail} Open Settings › Server › Email.",
    ),
    "transcriber": (
        False,
        "The transcriber cannot be reached for {transcriber_minutes} minutes",
        "The transcriber has not been seen for {transcriber_minutes} minutes.",
    ),
}
TEST_MESSAGE = "Test alert from RecallSpring. Alerts reach this phone."
EVERY = timedelta(hours=1)
# About control of an account: each one matters, so only a burst within a minute is one alert.
EVERY_KIND = dict.fromkeys(
    ("sign_in_link", "sign_in_link_cancelled", "second_step_removal", "second_step_removal_stopped"),
    timedelta(minutes=1),
)
MAX_URL = 500
TIMEOUT = 10.0
TRANSPORT: httpx.BaseTransport | None = None  # tests put a fake here


def _config_path() -> Path:
    return Path(get_settings().secrets_dir) / "alerts.json"


def _state_path() -> Path:
    return Path(get_settings().run_dir) / "alerts-state.json"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_private(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _config() -> dict[str, Any]:
    data = _read(_config_path())
    on = {k: bool(data.get("on", {}).get(k, default)) for k, (default, _, _) in KINDS.items()}
    return {"url": data.get("url") or None, "on": on}


def _numbers() -> dict[str, Any]:
    s = get_settings()
    return {
        "backup_days": s.alert_backup_days,
        "disk_gb": s.alert_disk_gb,
        "transcriber_minutes": s.alert_transcriber_minutes,
    }


def view() -> dict[str, Any]:
    cfg, numbers = _config(), _numbers()
    url = cfg["url"]
    state = _read(_state_path())
    return {
        "set": url is not None,
        "ends_with": url[-4:] if url else None,
        "kinds": [
            {"kind": k, "label": label.format(**numbers), "on": cfg["on"][k]} for k, (_, label, _) in KINDS.items()
        ],
        "last_sent_at": state.get("last_any"),
    }


def check_url(raw: str) -> str:
    url = raw.strip()
    if not url or len(url) > MAX_URL:
        raise ApiError(422, "alert_url_invalid", "Paste the full address of your ntfy topic or webhook.")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ApiError(422, "alert_url_invalid", "Use an https:// address.")
    if parts.username or parts.password or parts.fragment:
        raise ApiError(422, "alert_url_invalid", "Enter the address without a user name or #.")
    if not public_host(parts.hostname):
        raise ApiError(422, "alert_url_private", "The address must be on the internet (e.g. https://ntfy.sh/<topic>).")
    return url


def change(
    db: Any, operator: User, url: str | None, on: dict[str, bool] | None, remove: bool, request_id: str | None
) -> dict[str, Any]:
    """Set or replace the address, turn kinds on or off, or remove the address. Audited without the address."""
    cfg = _config()
    data: dict[str, Any] = {"url": cfg["url"], "on": cfg["on"]}
    if remove:
        data["url"] = None
    elif url is not None:
        data["url"] = check_url(url)
    for kind, value in (on or {}).items():
        if kind not in KINDS:
            raise ApiError(422, "alert_kind_unknown", "That alert does not exist.")
        data["on"][kind] = bool(value)
    _write_private(_config_path(), data)
    audit(
        db,
        actor_id=operator.id,
        action="alerts.changed",
        details={
            "address": "removed" if remove else ("replaced" if url is not None else "kept"),
            "on": sorted(k for k, v in data["on"].items() if v),
        },
        request_id=request_id,
    )
    return view()


def _post(url: str, message: str) -> bool:
    try:
        with httpx.Client(transport=TRANSPORT, timeout=TIMEOUT, follow_redirects=False) as client:
            r = client.post(
                url,
                content=message.encode("utf-8"),
                headers={"Title": "RecallSpring", "Content-Type": "text/plain; charset=utf-8"},
            )
        if r.status_code >= 300:
            log.warning("alert not delivered: the address answered %s", r.status_code)
            return False
        return True
    except httpx.HTTPError as exc:
        log.warning("alert not delivered: %s", type(exc).__name__)
        return False


SIGN_UP_TOLD = "sign_up:reason"
SEEN_KEPT = 500  # once_for keys remembered per kind


def send(kind: str, *, once_for: str | None = None, **values: Any) -> bool:
    """Send one alert if its kind is on and it was not sent within the hour. ``once_for``: send it only once for that
    key (e.g. a return host), ever; a key whose alert was held back by the hour is tried again next time. Never
    raises."""
    try:
        cfg = _config()
        if cfg["url"] is None or not cfg["on"].get(kind):
            return False
        state = _read(_state_path())
        seen = [k for k in state.get(f"{kind}:seen", []) if isinstance(k, str)]
        if once_for is not None and once_for in seen:
            return False
        last = state.get(kind)
        now = clock.now()
        if last and now - datetime.fromisoformat(last) < EVERY_KIND.get(kind, EVERY):
            return False
        message = KINDS[kind][2].format(**_numbers(), **values)
        if not _post(cfg["url"], message):
            return False
        state[kind] = state["last_any"] = now.isoformat()
        if once_for is not None:
            state[f"{kind}:seen"] = [*seen, once_for][-SEEN_KEPT:]
        _write_private(_state_path(), state)
        return True
    except Exception:  # noqa: BLE001 - an alert must never break the work that sends it
        log.exception("alert %s could not be sent", kind)
        return False


def send_test() -> bool:
    cfg = _config()
    if cfg["url"] is None:
        raise ApiError(409, "alerts_not_set", "Add the address of your ntfy topic or webhook first.")
    ok = _post(cfg["url"], TEST_MESSAGE)
    if not ok:
        raise ApiError(502, "alert_not_delivered", "The address did not accept the alert. Check it and try again.")
    return True


# ---------------------------------------------------------------- the worker's checks (every 10 minutes)


def _backup_problem(now: datetime) -> str | None:
    if not get_settings().backup_enabled:
        return None
    if backup.folder_missing():
        return "The backup disk is not connected (the backup folder is empty). Open Settings › Data & backups."
    st = backup.read_status()
    last_ok = backup._parse(st.get("last_success_at"))  # noqa: SLF001 - same package
    if backup._failed_last(st):  # noqa: SLF001
        return "Last night's backup failed. Open Settings › Data & backups."
    if last_ok is not None and now - last_ok > timedelta(days=get_settings().alert_backup_days):
        days = get_settings().alert_backup_days
        return f"No backup was made for {days} days. Open Settings › Data & backups."
    return None


def _tell_sign_up_pause() -> bool | None:
    """Once for each pause of open sign-up and each reason for it, not again every hour it lasts."""
    with new_session() as db:
        trouble = sign_up.trouble(db)
    state = _read(_state_path())
    reason, text = trouble or (None, "")
    if reason == state.get(SIGN_UP_TOLD):
        return None
    if reason is not None and not send("sign_up", sign_up=text):
        return False  # the next round tries again
    _write_private(_state_path(), {**_read(_state_path()), SIGN_UP_TOLD: reason})
    return None if reason is None else True


def check_all() -> dict[str, bool]:
    """The worker's round: backups, disk space and the transcriber. Nothing is sent when alerts are not set up."""
    cfg = _config()
    if cfg["url"] is None:
        return {}
    now, s = clock.now(), get_settings()
    sent: dict[str, bool] = {}
    if cfg["on"]["backup"] and (problem := _backup_problem(now)):
        sent["backup"] = send("backup", backup=problem)
    if cfg["on"]["disk"]:
        try:
            free = shutil.disk_usage(_existing(Path(s.storage_dir))).free
        except OSError:
            free = None
        if free is not None and free < s.alert_disk_gb * 1024**3:
            sent["disk"] = send("disk", free=f"{free / 1024**3:.1f} GB")
    if cfg["on"]["offsite"]:
        from .. import offsite

        for event, message in offsite.alert_messages():
            if send("offsite", offsite=message):
                offsite.mark_alerted(event)
            break  # one an hour at most; the next round sends the next
    if s.deployment == "cloud" and cfg["on"]["invitation_request"]:
        with new_session() as db:
            waiting = list(
                db.scalars(
                    select(InvitationRequest.id).where(
                        InvitationRequest.notified_at.is_(None), InvitationRequest.created_at > invitation_cutoff(now)
                    )
                )
            )
        if waiting:
            sent["invitation_request"] = send("invitation_request")
            if sent["invitation_request"]:
                with new_session() as db:
                    db.execute(
                        update(InvitationRequest).where(InvitationRequest.id.in_(waiting)).values(notified_at=now)
                    )
                    db.commit()
    if cfg["on"]["sign_up"] and (told := _tell_sign_up_pause()) is not None:
        sent["sign_up"] = told
    if cfg["on"]["mail"]:
        with new_session() as db:
            mail_trouble = mail.trouble(db)
        if mail_trouble:
            sent["mail"] = send("mail", mail=mail_trouble)
    if cfg["on"]["transcriber"]:
        with new_session() as db:
            nodes = db.scalar(
                select(func.count()).select_from(TranscriberNode).where(TranscriberNode.revoked_at.is_(None))
            )
            seen = db.scalar(select(func.max(TranscriberNode.last_seen_at)).where(TranscriberNode.revoked_at.is_(None)))
        if nodes and (seen is None or now - seen > timedelta(minutes=s.alert_transcriber_minutes)):
            sent["transcriber"] = send("transcriber")
    return sent


def _existing(path: Path) -> Path:
    while not path.exists() and path.parent != path:
        path = path.parent
    return path
