"""Off-site copy of the encrypted backups to Azure Blob, weekly (docs/offsite-azure.md, decided 2026-12-08).

Once a week, after the first good backup on or after Sunday (the server's time zone, backup.zone()), the newest
encrypted snapshot is uploaded to an Azure Blob container. Independent of the Cloud copy (cloud.py), which follows
every backup; both can run.

- **Add-only key.** The operator pastes a container SAS address with only Create and List: RecallSpring can add
  files and list them, never read, overwrite or delete what is there, so a broken or compromised server cannot
  destroy the off-site copies (Azure allows Create alone for new block blobs from service version 2026-04-06). A key
  with any other permission is refused. Azure deletes old copies itself (a lifecycle rule, 28 days, plus 7 days of
  soft delete), set up in Azure (the guide), not visible to an add-only key.
- **Self-contained copies.** ``weekly/<snapshot>/`` holds the snapshot and every sealed file it needs, laid out
  like a backup folder (``snapshots/<snapshot>/…`` and ``sealed/…``), so a downloaded folder restores with
  ``recallspring backup-restore --from <folder>`` or ``restore-learner --backups <folder>``. Shared files would be
  deleted by age while a newer copy still needs them, so nothing is shared between weeks.
- **Checked.** Each block is sent with its MD5 (Azure refuses a damaged one); the manifest goes last, so a copy with
  its manifest is complete; afterwards the listed names and sizes must match. The key cannot read, so nothing is
  downloaded again (the backup was test-restored locally when it was made).
- **Only encrypted backups** leave the server; setting it up needs encryption on.
- **The key is a secret:** kept sealed in the secrets folder (DPAPI on Windows, 0600 elsewhere), never in the
  database, a backup, History, the audit, a log or the browser; only the account, container, permissions and end
  date are shown. The key ends (``se``): warnings 60, 30 and 7 days before (Settings, Today, a phone alert), then
  the copy pauses clearly until a new key is pasted; local backups go on.
- Failures never affect the local backup; retries wait 15 min, 1 h, 4 h, 12 h. No model calls.
- Audited: backup.offsite_on, backup.offsite_key_replaced, backup.offsite_off, backup.offsite_failed (once per run
  of failures).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from . import backup, clock
from .ai import siwc_store as store

log = logging.getLogger(__name__)

VERSION = "2026-04-06"  # the first service version that accepts Create alone for Put Block / Put Block List
HOST_SUFFIX = ".blob.core.windows.net"
ACCOUNT_RE = re.compile(r"^[a-z0-9]{3,24}$")
CONTAINER_RE = re.compile(r"^(?!.*--)[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
NEEDED = {"c", "l"}
HARMLESS = {"a"}  # add (append blobs): adds only
MAX_URL = 2000
BLOCK = 8 * 1024 * 1024
LOCK_ID = 727_170_003  # one off-site copy at a time (backup.py ...001, cloud.py ...002)
KEEP_DAYS = 28  # Azure's lifecycle rule (the guide); with 7 days of soft delete: 35, the same as the local backups
SOFT_DELETE_DAYS = 7
WARN_DAYS = (60, 30, 7)
REFUSE_WITHIN = timedelta(days=7)  # a key ending sooner is not worth saving
LATE_AFTER = timedelta(days=9)  # no copy for this long: a phone alert
RETRY_WAITS = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=4), timedelta(hours=12))
ATTENTION_AFTER = timedelta(days=1)
TIMEOUT = httpx.Timeout(60.0, connect=15.0)
SNAPSHOT_FILES = (backup.DUMP_SEALED, backup.SECRET_MANIFEST, "manifest.json")  # manifest last: complete when there
GUIDE = "docs/offsite-azure.md"

# Tests replace these: the HTTP transport (a fake Azure) and how a background copy starts.
_transport: httpx.BaseTransport | None = None
_spawn: Callable[[Callable[[], Any]], None] = lambda f: threading.Thread(target=f, daemon=True).start()  # noqa: E731


class OffsiteError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Key:
    """A checked container SAS address. ``url`` is the secret; everything else may be shown."""

    url: str
    account: str
    container: str
    query: str
    permissions: str
    expires_at: datetime

    @property
    def base(self) -> str:
        return f"https://{self.account}{HOST_SUFFIX}/{self.container}"

    def public(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "container": self.container,
            "permissions": self.permissions,
            "expires_at": self.expires_at.isoformat(),
        }


# ---------------------------------------------------------------- the key


def _expiry(value: str) -> datetime:
    raw = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return datetime.combine(datetime.fromisoformat(raw).date(), time(23, 59, 59), tzinfo=UTC)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise OffsiteError("key_invalid", "The key's end date (se=) cannot be read.") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_key(raw: str | None) -> Key:
    """Check a pasted container SAS address. Nothing is sent anywhere."""
    url = (raw or "").strip()
    if not url or len(url) > MAX_URL:
        raise OffsiteError("key_invalid", "Paste the container's SAS address (Blob SAS URL) from the Azure portal.")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host.endswith(HOST_SUFFIX) or parts.port not in (None, 443):
        raise OffsiteError("key_invalid", f"Use the https address of an Azure Blob container (…{HOST_SUFFIX}/…).")
    if parts.username or parts.password or parts.fragment:
        raise OffsiteError("key_invalid", "Paste the address exactly as the Azure portal shows it.")
    account = host.removesuffix(HOST_SUFFIX)
    segments = [s for s in parts.path.split("/") if s]
    if not ACCOUNT_RE.match(account) or len(segments) != 1 or not CONTAINER_RE.match(segments[0]):
        raise OffsiteError(
            "key_not_container",
            "Use the SAS of one container (Containers › your container › Shared access tokens), not of the account "
            "or of a single file.",
        )
    params: dict[str, str] = {}
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k in params:
            raise OffsiteError("key_invalid", "The address repeats a parameter; paste it again from the portal.")
        params[k] = v
    if not params.get("sig") or not params.get("sp") or not params.get("se"):
        raise OffsiteError("key_invalid", "That address has no access key in it (sig, sp and se are missing).")
    if params.get("sr") != "c":
        raise OffsiteError(
            "key_not_container",
            "Use the SAS of one container (Containers › your container › Shared access tokens), not of the account "
            "or of a single file.",
        )
    perms = set(params["sp"])
    if not NEEDED <= perms:
        raise OffsiteError("key_permissions", "The key needs the permissions Create and List.")
    if extra := perms - NEEDED - HARMLESS:
        named = {"r": "Read", "w": "Write", "d": "Delete", "x": "Delete versions", "y": "Permanent delete"}
        what = ", ".join(sorted(named.get(p, p) for p in extra))
        raise OffsiteError(
            "key_too_strong",
            f"Make a key with only Create and List (this one also has {what}). A key that can delete or overwrite "
            "would let a broken server destroy the off-site copies too.",
        )
    if params.get("spr", "https") != "https":
        raise OffsiteError("key_invalid", "Choose HTTPS only for the key's allowed protocols.")
    expires = _expiry(params["se"])
    if expires <= clock.now() + REFUSE_WITHIN:
        raise OffsiteError("key_ending", "This key has ended or ends within 7 days. Make one that lasts longer.")
    return Key(url, account, segments[0], parts.query, params["sp"], expires)


# ---------------------------------------------------------------- stored key and status


def _key_path() -> Path:
    return store._dir() / "offsite-azure.bin"


def stored() -> Key | None:
    try:
        data = json.loads(store._open(_key_path().read_bytes()))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("url"), str):
        return None
    parts = urlsplit(data["url"])
    try:
        expires = _expiry(dict(parse_qsl(parts.query)).get("se", ""))
    except OffsiteError:
        return None
    account = (parts.hostname or "").removesuffix(HOST_SUFFIX)
    container = parts.path.strip("/")
    return Key(data["url"], account, container, parts.query, dict(parse_qsl(parts.query)).get("sp", ""), expires)


def _save(key: Key | None) -> None:
    if key is None:
        _key_path().unlink(missing_ok=True)
        return
    payload = {"url": key.url, "saved_at": clock.now().isoformat()}
    store._write_atomic(_key_path(), store._seal(json.dumps(payload).encode("utf-8")))


def _status_path() -> Path:
    from .config import get_settings

    return get_settings().run_dir / "offsite-status.json"


def read_status() -> dict[str, Any]:
    try:
        data = json.loads(_status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("state") == "failing" and (data.get("error") or {}).get("code") == "no_backup":
        data |= _WAITING  # recorded as a failure before 2026-12-09
    return data


WAITING_TEXT = "Only encrypted backups leave this server. The copy starts after the next encrypted backup."

# No encrypted backup yet (encryption was just turned on): not a failure, nothing to alert. The worker copies after
# the next encrypted backup (due() needs one).
_WAITING: dict[str, Any] = {
    "state": "waiting",
    "waiting_for": "backup",
    "error": None,
    "failures": 0,
    "failing_since": None,
    "next_try_at": None,
    "progress": None,
}


def _update_status(**changes: Any) -> dict[str, Any]:
    st = read_status() | changes
    backup._write_json(_status_path(), st)
    return st


# ---------------------------------------------------------------- Azure


def _http() -> httpx.Client:
    return httpx.Client(transport=_transport, timeout=TIMEOUT, follow_redirects=False)


def _url(key: Key, name: str | None, **params: str) -> str:
    path = key.base + ("/" + quote(name, safe="/") if name else "")
    extra = "&".join(f"{k}={quote(v, safe='')}" for k, v in params.items())
    return f"{path}?{extra + '&' if extra else ''}{key.query}"


def _headers(**more: str) -> dict[str, str]:
    return {"x-ms-version": VERSION, **more}


def _error_code(r: httpx.Response) -> str:
    return r.headers.get("x-ms-error-code", "")


def _check(r: httpx.Response) -> httpx.Response:
    """Turn Azure's answer into an OffsiteError, without echoing anything that could hold the key."""
    if r.status_code < 300:
        return r
    code = _error_code(r)
    if r.status_code in (401, 403):
        raise OffsiteError(
            "denied",
            "Azure refused the key: it may have ended, been withdrawn, or lack Create and List. Paste a new one.",
        )
    if r.status_code == 404 and code == "ContainerNotFound":
        raise OffsiteError("missing", "The container is not there any more. Check it in the Azure portal.")
    if r.status_code == 409 and code == "BlobAlreadyExists":
        raise OffsiteError("exists", "That file is in Azure already.")
    if r.status_code == 400 and code in ("Md5Mismatch", "InvalidMd5"):
        raise OffsiteError("damaged", "A part of a file arrived damaged in Azure. RecallSpring tries again.")
    if r.status_code >= 500 or r.status_code == 429:
        raise OffsiteError("unreachable", f"Azure is busy or unreachable ({r.status_code}). RecallSpring tries again.")
    raise OffsiteError("refused", f"Azure refused the upload ({r.status_code} {code or 'error'}).")


def _request(http: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    try:
        return _check(http.request(method, url, **kwargs))
    except httpx.HTTPError as exc:
        raise OffsiteError("unreachable", f"Azure could not be reached ({type(exc).__name__}). Tries again.") from exc


def _md5(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode()


def list_blobs(http: httpx.Client, key: Key, prefix: str) -> dict[str, int]:
    """Names and sizes under ``prefix`` (committed blobs only)."""
    found: dict[str, int] = {}
    marker = ""
    for _ in range(1000):  # 5000 per page: far more than one copy holds
        params = {"restype": "container", "comp": "list", "prefix": prefix}
        if marker:
            params["marker"] = marker
        r = _request(http, "GET", _url(key, None, **params), headers=_headers())
        if len(r.content) > 50 * 1024 * 1024:
            raise OffsiteError("refused", "Azure's list was too large to read.")
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError as exc:
            raise OffsiteError("refused", "Azure's list could not be read.") from exc
        for blob in root.iter("Blob"):
            name = blob.findtext("Name") or ""
            size = blob.findtext("Properties/Content-Length") or "0"
            if name:
                found[name] = int(size) if size.isdigit() else -1
        marker = root.findtext("NextMarker") or ""
        if not marker:
            break
    return found


def put_small(http: httpx.Client, key: Key, name: str, data: bytes) -> None:
    headers = _headers(**{"x-ms-blob-type": "BlockBlob", "Content-MD5": _md5(data), "If-None-Match": "*"})
    _request(http, "PUT", _url(key, name), content=data, headers=headers)


def put_file(http: httpx.Client, key: Key, name: str, path: Path, on_bytes: Callable[[int], None]) -> int:
    """Upload a file in 8 MiB blocks, each with its MD5, then commit the list (only now does the blob exist)."""
    whole = hashlib.md5(usedforsecurity=False)
    ids: list[str] = []
    size = 0
    with path.open("rb") as f:
        while chunk := f.read(BLOCK):
            block_id = base64.b64encode(f"{len(ids):08d}".encode()).decode()
            _request(
                http,
                "PUT",
                _url(key, name, comp="block", blockid=block_id),
                content=chunk,
                headers=_headers(**{"Content-MD5": _md5(chunk)}),
            )
            whole.update(chunk)
            ids.append(block_id)
            size += len(chunk)
            on_bytes(len(chunk))
    body = '<?xml version="1.0" encoding="utf-8"?><BlockList>'
    body += "".join(f"<Latest>{i}</Latest>" for i in ids) + "</BlockList>"
    headers = _headers(
        **{
            "Content-Type": "application/xml",
            "x-ms-blob-content-md5": base64.b64encode(whole.digest()).decode(),
            "If-None-Match": "*",
        }
    )
    _request(http, "PUT", _url(key, name, comp="blocklist"), content=body.encode(), headers=headers)
    return size


def check_key(key: Key) -> dict[str, Any]:
    """Write a small test file and find it in the list: the key adds and lists. Azure deletes it with the copies."""
    name = f"check/{clock.now().strftime(backup.STAMP)}-{uuid.uuid4().hex[:6]}.txt"
    with _http() as http:
        put_small(http, key, name, b"RecallSpring off-site copy check. Azure deletes this file after 28 days.\n")
        if name not in list_blobs(http, key, "check/"):
            raise OffsiteError("refused", "The test file was written but Azure does not list it. Check the key.")
    return key.public() | {"test_file": name}


# ---------------------------------------------------------------- what to copy, and when


def _encrypted_snapshots() -> list[Path]:
    return [p for p in backup.snapshots() if backup._manifest(p).get("encrypted")]


def _snapshot_time(name: str) -> datetime:
    return datetime.strptime(name, backup.STAMP).replace(tzinfo=UTC)


def week_start(now: datetime | None = None) -> datetime:
    """The most recent Sunday 00:00 in the server's time zone."""
    tz = backup.zone()
    local = (now or clock.now()).astimezone(tz)
    day = local.date() - timedelta(days=(local.weekday() + 1) % 7)
    return datetime.combine(day, time(0, 0), tzinfo=tz)


def paused(key: Key | None = None) -> bool:
    key = key or stored()
    return key is not None and key.expires_at <= clock.now()


def due() -> bool:
    """Set up, not paused or waiting before a retry, and this week's copy not made yet with a backup from this week
    (Sunday 00:00 on) at hand."""
    key = stored()
    if key is None or paused(key):
        return False
    st = read_status()
    nxt = backup._parse(st.get("next_try_at"))
    if nxt is not None and clock.now() < nxt:
        return False
    snaps = _encrypted_snapshots()
    if not snaps:
        return False
    start = week_start()
    if _snapshot_time(snaps[-1].name) < start:
        return False
    last = backup._parse(st.get("last_success_at"))
    return last is None or last < start


def _files(snap: Path) -> list[tuple[Path, str]]:
    """Local file and Azure name for everything the snapshot needs; the manifest last."""
    root = backup.backup_root()
    m = backup._manifest(snap)
    prefix = f"weekly/{snap.name}/"
    out: list[tuple[Path, str]] = []
    for name in m.get("files", {}).get("sealed", []):
        if backup.SEALED_RE.match(name):
            out.append((root / "sealed" / name, f"{prefix}sealed/{name}"))
    for name in SNAPSHOT_FILES:
        out.append((snap / name, f"{prefix}snapshots/{snap.name}/{name}"))
    return out


@contextmanager
def _locked() -> Iterator[None]:
    engine = create_engine(backup._db_url(), pool_pre_ping=True)
    try:
        try:
            conn = engine.connect()
        except SQLAlchemyError as exc:
            raise OffsiteError("busy", "Could not connect to the database.") from exc
        with conn:
            got = conn.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": LOCK_ID}).scalar_one()
            conn.commit()
            if not got:
                raise OffsiteError("busy", "An off-site copy is running right now.")
            try:
                yield
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
                conn.commit()
    finally:
        engine.dispose()


def copy(
    reason: str = "scheduled", *, actor_id: uuid.UUID | None = None, request_id: str | None = None
) -> dict[str, Any]:
    """Upload the newest encrypted backup. Never raises OffsiteError to the worker: a failure is recorded and
    retried later."""
    key = stored()
    if key is None:
        return read_status()
    started = clock.now()
    try:
        if paused(key):
            raise OffsiteError("paused", f"The key ended on {key.expires_at:%d %b %Y}. Paste a new one.")
        with _locked():
            return _copy_locked(key, started, reason)
    except OffsiteError as exc:
        if exc.code == "busy":
            return read_status()
        return _record_failure(exc, started, actor_id, request_id)
    except Exception as exc:  # noqa: BLE001 - recorded without details that could hold the key
        log.error("off-site copy failed unexpectedly (%s)", type(exc).__name__)
        error = OffsiteError("unexpected", f"Unexpected error: {type(exc).__name__}. RecallSpring tries again later.")
        return _record_failure(error, started, actor_id, request_id)


def _copy_locked(key: Key, started: datetime, reason: str) -> dict[str, Any]:
    snaps = _encrypted_snapshots()
    if not snaps:
        log.info("off-site copy waits for the first encrypted backup")
        return _update_status(last_attempt_at=started.isoformat(), **_WAITING)
    snap = snaps[-1]
    files = _files(snap)
    total = 0
    for path, _ in files:
        if not path.is_file():
            raise OffsiteError("changed", "The backup changed while it was copied (a newer one replaced it).")
        total += path.stat().st_size
    progress = {"snapshot": snap.name, "files": len(files), "done": 0, "bytes": total, "sent": 0}
    _update_status(state="copying", waiting_for=None, last_attempt_at=started.isoformat(), progress=progress)
    sent = 0

    def count(n: int) -> None:
        nonlocal sent
        sent += n

    with _http() as http:
        there = list_blobs(http, key, f"weekly/{snap.name}/")
        for done, (path, name) in enumerate(files, 1):
            size = path.stat().st_size
            if name in there:
                if there[name] != size:
                    raise OffsiteError(
                        "mismatch",
                        "Azure has a different file with that name and the key cannot replace it. The next week's "
                        "copy goes to a new folder.",
                    )
            else:
                try:
                    put_file(http, key, name, path, count)
                except OffsiteError as exc:
                    if exc.code != "exists":  # a retry after the commit got lost: checked by the list below
                        raise
            _update_status(progress=progress | {"done": done, "sent": sent})
        listed = list_blobs(http, key, f"weekly/{snap.name}/")
    wrong = [n for p, n in files if listed.get(n) != p.stat().st_size]
    if wrong:
        raise OffsiteError("check_failed", f"{len(wrong)} file(s) in Azure do not match the backup. Tries again.")
    st = read_status()
    copies = [c for c in st.get("copies", []) if c.get("snapshot") != snap.name]
    copies.append({"snapshot": snap.name, "at": clock.now().isoformat(), "bytes": total})
    cutoff = clock.now() - timedelta(days=KEEP_DAYS)
    copies = [c for c in copies if (backup._parse(c.get("at")) or clock.now()) >= cutoff][-12:]
    st.update(
        state="ok",
        last_success_at=clock.now().isoformat(),
        last_snapshot=snap.name,
        bytes=total,
        files=len(files),
        copies=copies,
        progress=None,
        error=None,
        failures=0,
        failing_since=None,
        next_try_at=None,
        reason=reason,
    )
    backup._write_json(_status_path(), st)
    log.info("off-site copy done: %s (%s files)", snap.name, len(files))
    return st


def _record_failure(
    exc: OffsiteError, started: datetime, actor_id: uuid.UUID | None, request_id: str | None
) -> dict[str, Any]:
    st = read_status()
    first = not st.get("failing_since")
    failures = int(st.get("failures") or 0) + 1
    wait = RETRY_WAITS[min(failures, len(RETRY_WAITS)) - 1]
    stopping = exc.code in ("paused", "denied")  # waits for a new key
    st.update(
        state="paused" if exc.code == "paused" else "failing",
        last_attempt_at=started.isoformat(),
        error={"code": exc.code, "message": exc.message, "at": clock.now().isoformat()},
        failures=failures,
        failing_since=st.get("failing_since") or started.isoformat(),
        next_try_at=(clock.now() + (max(wait, timedelta(hours=12)) if stopping else wait)).isoformat(),
        progress=None,
    )
    backup._write_json(_status_path(), st)
    if first:
        backup._audit(actor_id, "backup.offsite_failed", {"code": exc.code}, request_id)
    log.warning("off-site copy failed (%s)", exc.code)
    return st


def copy_if_due() -> bool:
    """Called by the worker after its backup check. Never raises."""
    try:
        if not due():
            return False
        copy("scheduled")
    except Exception:  # noqa: BLE001 - the worker must keep processing jobs
        log.error("scheduled off-site copy crashed")
    return True


def copy_in_background(*, actor_id: uuid.UUID | None = None, request_id: str | None = None) -> None:
    """Copy now (Settings), without holding the request: the page follows the status."""
    _update_status(state="copying", next_try_at=None, progress=None)
    _spawn(lambda: copy("manual", actor_id=actor_id, request_id=request_id))


# ---------------------------------------------------------------- set up, replace, stop


def set_key(raw: str | None, *, actor_id: uuid.UUID | None = None, request_id: str | None = None) -> dict[str, Any]:
    """Check the key (with a test file), keep it, and audit. The caller starts the first copy."""
    if backup.encryption() is None:
        raise OffsiteError("needs_encryption", "Turn on encryption first: only encrypted backups leave this server.")
    key = parse_key(raw)
    check_key(key)
    before = stored()
    _save(key)
    st = read_status()
    if st.get("state") in (None, "paused", "failing"):
        st["state"] = "waiting"
    st.update(error=None, failures=0, failing_since=None, next_try_at=None, alerted=[])
    backup._write_json(_status_path(), st)
    details = key.public() | {"before": before.public() if before else None}
    backup._audit(actor_id, "backup.offsite_key_replaced" if before else "backup.offsite_on", details, request_id)
    return view()


def stop(*, actor_id: uuid.UUID | None = None, request_id: str | None = None) -> None:
    """Forget the key. The copies in Azure stay until Azure deletes them (the key could not delete them anyway)."""
    key = stored()
    _save(None)
    _status_path().unlink(missing_ok=True)
    if key is not None:
        backup._audit(actor_id, "backup.offsite_off", key.public(), request_id)


# ---------------------------------------------------------------- views, Today, alerts


def _days_left(key: Key) -> int:
    return max(0, (key.expires_at - clock.now()).days)


def next_copy_at(st: dict[str, Any]) -> datetime | None:
    last = backup._parse(st.get("last_success_at"))
    if last is None:
        return None
    return week_start(last) + timedelta(days=7)


def view() -> dict[str, Any]:
    """What Settings shows. Never the key itself."""
    key = stored()
    if key is None:
        return {"state": "off", "keep_days": KEEP_DAYS, "guide": GUIDE}
    st = read_status()
    state = "paused" if paused(key) else st.get("state", "waiting")
    nxt = next_copy_at(st)
    return key.public() | {
        "state": state,
        "keep_days": KEEP_DAYS,
        "guide": GUIDE,
        "days_left": _days_left(key),
        "ends_soon": _days_left(key) <= WARN_DAYS[0],
        "last_success_at": st.get("last_success_at"),
        "last_snapshot": st.get("last_snapshot"),
        "bytes": st.get("bytes"),
        "files": st.get("files"),
        "copies": len(st.get("copies", [])),
        "next_copy_at": nxt.isoformat() if nxt else None,
        "error": st.get("error") if state in ("failing", "paused") else None,
        "waiting_for": st.get("waiting_for") if state == "waiting" else None,
        "next_try_at": st.get("next_try_at"),
        "progress": st.get("progress"),
    }


def attention_item() -> dict[str, Any] | None:
    """Today › Needs attention (the operator): paused at once, the key ending within 60 days, or a day of failures."""
    key = stored()
    if key is None:
        return None
    item: dict[str, Any] = {"kind": "offsite", "id": None, "course_id": None}
    if paused(key):
        return item | {
            "title": "Off-site copy paused",
            "text": f"Its Azure key ended on {key.expires_at:%d %b %Y}. Local backups go on. Paste a new key in "
            "Settings → Data & backups.",
        }
    st = read_status()
    since = backup._parse(st.get("failing_since"))
    if st.get("state") == "failing" and since is not None and clock.now() - since >= ATTENTION_AFTER:
        return item | {"title": "Off-site copy is failing", "text": str((st.get("error") or {}).get("message", ""))}
    if (days := _days_left(key)) <= WARN_DAYS[0]:
        return item | {
            "title": f"Off-site copy key ends in {days} days",
            "text": f"Make a new key in the Azure portal (Create and List) and paste it in Settings → Data & backups "
            f"before {key.expires_at:%d %b %Y}, or the weekly copy pauses.",
        }
    return None


def alert_messages() -> list[tuple[str, str]]:
    """Phone alerts not sent yet, each once per event: (event, message). Never names a learner."""
    key = stored()
    if key is None:
        return []
    st = read_status()
    done = set(st.get("alerted", []))
    out: list[tuple[str, str]] = []
    where = "Open Settings › Data & backups."
    if paused(key):
        out.append((f"paused-{key.expires_at.date()}", f"The off-site copy is paused: its Azure key ended. {where}"))
        return [m for m in out if m[0] not in done]
    if st.get("state") == "failing" and st.get("failing_since"):
        code = (st.get("error") or {}).get("code", "error")
        out.append((f"failing-{st['failing_since']}", f"The off-site copy failed ({code}). {where}"))
    last = backup._parse(st.get("last_success_at"))
    if last is not None and clock.now() - last > LATE_AFTER:
        out.append((f"late-{st['last_success_at']}", f"No off-site copy was made for {LATE_AFTER.days} days. {where}"))
    days = _days_left(key)
    for limit in sorted(WARN_DAYS):  # the nearest threshold: 7 before 30 before 60
        if days <= limit:
            event = f"ends-{limit}-{key.expires_at.date()}"
            out.append((event, f"The off-site copy's Azure key ends in {days} days. Paste a new one. {where}"))
            break
    return [m for m in out if m[0] not in done]


def mark_alerted(event: str) -> None:
    st = read_status()
    st["alerted"] = [*st.get("alerted", []), event][-30:]
    backup._write_json(_status_path(), st)


def keep_days() -> int | None:
    """How long a copy in Azure can still hold data, when an off-site copy is set up (for the removed list)."""
    return KEEP_DAYS + SOFT_DELETE_DAYS if stored() is not None else None
