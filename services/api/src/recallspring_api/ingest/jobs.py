"""PostgreSQL job queue and worker for deterministic background work (never model calls).

Jobs are claimed with ``FOR UPDATE SKIP LOCKED`` and a lease, processed outside any transaction, then
finalized in a new transaction. Unexpected failures retry with backoff up to ``job_max_attempts``.

Fair turns (ADR-016 §7, 2026-12-07): each learner has at most one job running, and the next job goes to the learner
whose last job started longest ago, so one learner's 50 uploads no longer hold up everyone else's. A running job
renews its lease every minute, so a long one (a large export, a big slide deck) is never started a second time.
The server's own work (backups, the cloud copy, removing for good, expiries) runs in a thread of its own beside
the learners' queue: a long backup no longer stops uploads.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session

from .. import backup, clock, cloud, offsite, runtime, singleton
from ..config import get_settings
from ..db import new_session
from ..models import Job, Source, SourceSection
from ..services import exports
from ..services.events import learning_event
from ..services.exports import MAKE_EXPORT
from . import extract as extractor
from . import pages, waveform
from .storage import blob_path, render_key

log = logging.getLogger("recallspring.worker")

EXTRACT_SOURCE = "extract_source"
RENDER_PAGES = "render_pages"  # Office and OpenDocument files: LibreOffice makes the PDF the web app shows (pages.py)
AUDIO_WAVEFORM = "audio_waveform"  # audio: ffmpeg draws the waveform and reads the exact length (waveform.py)
TRANSCRIBE_PREPARE = "transcribe_prepare"  # audio: cut into pieces for the transcriber (services/transcription.py)


class JobFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def enqueue(db: Session, *, user_id: uuid.UUID, type: str, payload: dict[str, Any]) -> Job:
    job = Job(user_id=user_id, type=type, payload=payload, state="queued", run_after=clock.now())
    db.add(job)
    return job


def _claim(db: Session) -> Job | None:
    now = clock.now()
    settings = get_settings()
    for _ in range(20):  # skip jobs given up below; the rest wait for the next round
        job = _next_job(db, now)
        if job is None:
            return None
        if job.state == "running" and job.attempts >= settings.job_max_attempts:
            # Its worker died (or was killed) on every attempt: stop here instead of dying again.
            log.error("job %s given up after %s attempts: the worker stopped during it", job.id, job.attempts)
            give_up(db, job, "worker_stopped")
            db.flush()  # so the next look no longer finds it
            continue
        job.state = "running"
        job.attempts += 1
        job.started_at = now
        job.locked_until = now + timedelta(seconds=settings.job_lease_seconds)
        return job
    return None


def give_up(db: Session, job: Job, code: str) -> None:
    """End a job for good, and say so where the learner looks: on the file or on the transcription."""
    job.state, job.locked_until, job.last_error = "failed", None, code[:200]
    if job.type == EXTRACT_SOURCE:
        _fail_extract(db, job, code)
    elif job.type == TRANSCRIBE_PREPARE and job.payload.get("transcription_id"):
        from ..models import Transcription

        t = db.get(Transcription, uuid.UUID(job.payload["transcription_id"]))
        if t is not None and t.status == "preparing":
            t.status, t.error, t.finished_at = "failed", code[:60], clock.now()


def _ready(now: Any) -> Any:
    return or_(
        (Job.state == "queued") & (Job.run_after <= now),
        (Job.state == "running") & (Job.locked_until < now),  # lease expired: worker died
    )


# Each learner's first ready job, learners without a running job only, the learner whose last job started longest
# ago first (never started: first of all). PostgreSQL only, like the rest of the queue.
_TURNS = text(
    """
    SELECT f.id, f.user_id FROM (
        SELECT DISTINCT ON (j.user_id) j.id, j.user_id, j.run_after, j.created_at
        FROM jobs j
        WHERE ((j.state = 'queued' AND j.run_after <= :now) OR (j.state = 'running' AND j.locked_until < :now))
          AND NOT EXISTS (
              SELECT 1 FROM jobs b WHERE b.user_id = j.user_id AND b.state = 'running' AND b.locked_until >= :now
          )
        ORDER BY j.user_id, j.run_after, j.created_at
    ) f
    LEFT JOIN LATERAL (SELECT max(s.started_at) AS last FROM jobs s WHERE s.user_id = f.user_id) l ON true
    ORDER BY l.last NULLS FIRST, f.run_after, f.created_at
    LIMIT 20
    """
)


def _next_job(db: Session, now: Any) -> Job | None:
    """The next job in fair turns, locked for this worker. A second worker skips what this one holds: the learner
    (a transaction-level advisory lock, so two workers never start two jobs of one learner) and the row."""
    for job_id, user_id in db.execute(_TURNS, {"now": now}).all():
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:u, 16))"), {"u": str(user_id)}):
            continue  # another worker is claiming for this learner right now
        busy = db.scalar(
            select(Job.id).where(Job.user_id == user_id, Job.state == "running", Job.locked_until >= now).limit(1)
        )
        if busy is not None:
            continue  # claimed by another worker since the list was read
        job = db.scalar(select(Job).where(Job.id == job_id, _ready(now)).with_for_update(skip_locked=True))
        if job is not None:
            return job
    return None


def files_ahead(db: Session, user_id: uuid.UUID, source_id: uuid.UUID) -> int | None:
    """How many of the learner's own files are read before this one (None when it is not waiting). Never counts
    other learners' work."""
    mine = db.scalar(
        select(Job.created_at)
        .where(
            Job.user_id == user_id,
            Job.type == EXTRACT_SOURCE,
            Job.state == "queued",
            Job.payload["source_id"].astext == str(source_id),
        )
        .order_by(Job.created_at.desc())
        .limit(1)
    )
    if mine is None:
        return None
    return (
        db.scalar(
            select(func.count(Job.id)).where(
                Job.user_id == user_id,
                Job.type == EXTRACT_SOURCE,
                Job.state.in_(("queued", "running")),
                Job.created_at < mine,
            )
        )
        or 0
    )


def queue_view(db: Session) -> dict[str, Any]:
    """For Settings › Server: how much waits, from how many learners, and the longest wait (numbers only)."""
    now = clock.now()
    waiting, learners, oldest = db.execute(
        select(func.count(Job.id), func.count(func.distinct(Job.user_id)), func.min(Job.created_at)).where(
            Job.state == "queued", Job.run_after <= now
        )
    ).one()
    return {
        "waiting": int(waiting or 0),
        "learners": int(learners or 0),
        "longest_wait_seconds": int((now - oldest).total_seconds()) if oldest is not None else 0,
    }


class _KeepLease:
    """While a job runs, renew its lease every fifth of the lease (every minute by default). A worker that stops
    stops renewing, so its job is taken up again once the lease runs out, as before."""

    def __init__(self, job_id: uuid.UUID) -> None:
        self.job_id = job_id
        self.lease = get_settings().job_lease_seconds
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"lease-{job_id}", daemon=True)

    def __enter__(self) -> _KeepLease:
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop.set()
        self.thread.join(timeout=10)

    def _run(self) -> None:
        while not self.stop.wait(max(1.0, self.lease / 5)):
            try:
                renew(self.job_id, self.lease)
            except Exception:  # noqa: BLE001 - e.g. the database restarts: the next renewal tries again
                log.exception("job %s: renewing its lease failed", self.job_id)


def renew(job_id: uuid.UUID, lease_seconds: int) -> bool:
    """Push a running job's lease forward. Returns False when it is no longer running."""
    with new_session() as db:
        done = db.execute(
            update(Job)
            .where(Job.id == job_id, Job.state == "running")
            .values(locked_until=clock.now() + timedelta(seconds=lease_seconds))
        )
        db.commit()
        return bool(done.rowcount)  # type: ignore[attr-defined]


# ---------------------------------------------------------------- extract_source


def storable(text: str) -> str:
    """Text PostgreSQL accepts: a NUL character (refused in text columns) and a lone surrogate (not UTF-8) become
    U+FFFD, one character for one, so offsets into the text stay right (2026-12-06)."""
    if "\x00" in text:
        text = text.replace("\x00", "\ufffd")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = "".join("\ufffd" if 0xD800 <= ord(c) <= 0xDFFF else c for c in text)
    return text


def run_extraction(kind: str, path: str, max_pages: int, suffix: str = "") -> extractor.Result:
    """Run the extractor in a separate Python process with a wall-clock timeout."""
    settings = get_settings()
    if settings.extraction_isolation == "inprocess":
        return extractor.extract(Path(path), kind, max_pages, suffix)
    cmd = [sys.executable, "-I", "-m", "recallspring_api.ingest.extract", kind, path, str(max_pages), suffix]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd, capture_output=True, timeout=settings.extraction_timeout_seconds, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise JobFailure("extraction_timeout") from exc
    if proc.returncode != 0:
        raise JobFailure("extraction_crashed")
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
        sections = [extractor.Section(**s) for s in data.pop("sections")]
        return extractor.Result(sections=sections, **data)
    except (ValueError, TypeError, KeyError) as exc:
        raise JobFailure("extraction_crashed") from exc


def _start_extract(db: Session, job: Job) -> tuple[str, str, int, str] | None:
    source = db.get(Source, uuid.UUID(job.payload["source_id"]))
    if source is None or source.deleted_at is not None or source.version != job.payload["version"]:
        return None  # superseded or removed: nothing to do
    source.parse_state = "processing"
    suffix = Path(source.filename).suffix.lower()[:20]
    return source.kind, str(blob_path(source.storage_key)), get_settings().max_pdf_pages, suffix


def _finish_extract(db: Session, job: Job, result: extractor.Result) -> None:
    source = db.get(Source, uuid.UUID(job.payload["source_id"]))
    if source is None or source.version != job.payload["version"]:
        return
    now = clock.now()
    source.parse_state = result.status
    source.parse_error = result.error_code
    source.parse_notes = [storable(n) if isinstance(n, str) else n for n in result.notes]
    source.parser_version = result.parser_version
    source.page_count = result.page_count
    source.parsed_at = now
    for s in result.sections:
        db.add(
            SourceSection(
                user_id=source.user_id,
                source_id=source.id,
                source_version=source.version,
                position=s.position,
                page=s.page,
                heading=storable(s.heading) if s.heading is not None else None,
                citation_label=storable(s.citation_label[:160]),
                text=storable(s.text),
                char_start=s.char_start,
                char_end=s.char_end,
                parser_version=result.parser_version,
            )
        )
    learning_event(
        db,
        user_id=source.user_id,
        entity_type="source",
        entity_id=source.id,
        event_type="source.parsed",
        payload={
            "state": result.status,
            "error": result.error_code,
            "sections": len(result.sections),
            "version": source.version,
        },
        request_id=None,
    )


def _fail_extract(db: Session, job: Job, code: str) -> None:
    source = db.get(Source, uuid.UUID(job.payload["source_id"]))
    if source is not None and source.version == job.payload["version"]:
        source.parse_state = "failed"
        source.parse_error = code
        source.parsed_at = clock.now()


def _start_render(db: Session, job: Job) -> tuple[str, str, Path] | None:
    source = db.get(Source, uuid.UUID(job.payload["source_id"]))
    if source is None or source.deleted_at is not None:
        return None
    return source.kind, render_key(source.user_id, source.sha256), blob_path(source.storage_key)


def _start_waveform(db: Session, job: Job) -> tuple[uuid.UUID, str, Path, str] | None:
    source = db.get(Source, uuid.UUID(job.payload["source_id"]))
    if source is None or source.deleted_at is not None or source.kind != "audio":
        return None
    return source.id, render_key(source.user_id, source.sha256), blob_path(source.storage_key), source.mime_type


def _finish_waveform(source_id: uuid.UUID, result: dict[str, Any]) -> None:
    duration = result.get("duration")
    if not isinstance(duration, int | float) or not 0 < duration <= waveform.MAX_SECONDS:
        return
    with new_session() as db:
        source = db.get(Source, source_id, with_for_update=True)
        if source is not None and (source.duration_seconds is None or abs(source.duration_seconds - duration) > 0.5):
            source.duration_seconds = float(duration)
            db.commit()


# ---------------------------------------------------------------- worker loop


def run_once() -> bool:
    """Claim and process one job. Returns False when no job was available."""
    settings = get_settings()
    error: str | None = None
    result: extractor.Result | None = None
    export_id = work = render = audio = to_cut = None
    with new_session() as db:
        job = _claim(db)
        if job is None:
            db.commit()  # jobs given up while claiming
            return False
        job_id = job.id
        db.commit()  # the attempt counts even if preparing it fails below
        try:
            export_id = job.payload.get("export_id") if job.type == MAKE_EXPORT else None
            work = _start_extract(db, job) if job.type == EXTRACT_SOURCE else None
            render = _start_render(db, job) if job.type == RENDER_PAGES else None
            audio = _start_waveform(db, job) if job.type == AUDIO_WAVEFORM else None
            to_cut = job.payload.get("transcription_id") if job.type == TRANSCRIBE_PREPARE else None
            db.commit()
        except Exception:  # noqa: BLE001 - e.g. a malformed payload: the job fails, the worker goes on
            db.rollback()
            log.exception("job %s could not be started", job_id)
            error = "unexpected_error"
            export_id = work = render = audio = to_cut = None

    try:
        with _KeepLease(job_id):
            _work(to_cut, export_id, render, audio)
            if work is not None:
                result = run_extraction(*work)
    except JobFailure as exc:
        error = exc.code
    except Exception:  # noqa: BLE001 - one job's failure must never stop the worker for everyone
        log.exception("job %s failed unexpectedly", job_id)
        error = "unexpected_error"

    try:
        state = _finish(job_id, error, result, settings.job_max_attempts)
    except Exception:  # noqa: BLE001 - e.g. the result cannot be stored: the job fails or retries instead
        log.exception("job %s: storing its result failed", job_id)
        error = "store_failed"
        state = _finish(job_id, error, None, settings.job_max_attempts)
    log.info("job %s finished state=%s error=%s", job_id, state, error)
    return True


def _work(to_cut: Any, export_id: Any, render: Any, audio: Any) -> None:
    """The work of one job other than extraction (each keeps its outcome on its own row or files)."""
    if to_cut is not None:  # the outcome is kept on the transcription (services/transcription.py)
        from ..services import transcription

        transcription.prepare(uuid.UUID(to_cut))
    if export_id is not None:  # an export reports its own outcome on its row (services/export_build.py)
        from ..services import export_build

        export_build.build(uuid.UUID(export_id))
    if render is not None:  # the outcome is kept next to the pages (pages.py), so it never fails the job
        pages.prepare(*render)
    if audio is not None:  # likewise kept with the waveform (waveform.py); the exact length goes on the source
        _finish_waveform(audio[0], waveform.prepare(*audio[1:]))


def _finish(job_id: uuid.UUID, error: str | None, result: extractor.Result | None, max_attempts: int) -> str:
    with new_session() as db:
        job = db.get(Job, job_id, with_for_update=True)
        assert job is not None
        if error is None:
            if result is not None:
                _finish_extract(db, job, result)
            job.state, job.locked_until, job.last_error = "succeeded", None, None
        elif job.attempts >= max_attempts:
            give_up(db, job, error)
        else:
            job.state, job.locked_until, job.last_error = "queued", None, error
            job.run_after = clock.now() + timedelta(seconds=30 * 2 ** (job.attempts - 1))
        db.commit()
        return job.state


def run_pending(limit: int = 100) -> int:
    processed = 0
    while processed < limit and run_once():
        processed += 1
    return processed


BACKUP_CHECK_SECONDS = 600
SERVER_WAKE_SECONDS = 5.0
MAIL_CHECK_SECONDS = 30.0


def run_worker(poll_seconds: float = 2.0, should_stop: Callable[[], bool] = lambda: False) -> None:
    """Process the learners' jobs and write a heartbeat every 30 seconds (runtime.py). Beside it, in a thread of its
    own, the server's work: every 10 minutes a backup when one is due (backup.py), the cloud copy, expiries and
    removing for good, and each learner's own cloud folder. Nothing that goes wrong in one round stops either: it
    is logged and the next round starts (2026-12-06)."""
    log.info("worker started")
    stop = threading.Event()
    server = threading.Thread(target=_server_loop, args=(stop,), name="recallspring-server-work", daemon=True)
    server.start()
    due = {"heartbeat": 0.0}
    try:
        while not should_stop():
            try:
                busy = _round(due)
            except Exception:  # noqa: BLE001 - e.g. the database restarts: log, wait a little, go on
                log.exception("worker round failed; trying again shortly")
                time.sleep(max(poll_seconds, 5.0))
                continue
            if not busy:
                time.sleep(poll_seconds)
    finally:
        stop.set()
        server.join(timeout=60)  # a backup in progress goes on in the background until the process ends


def _round(due: dict[str, float]) -> bool:
    """The heartbeat when due, then at most one job. Returns whether a job was done."""
    if time.monotonic() >= due["heartbeat"]:
        singleton.keep("worker")  # still the only worker (ADR-016 §4); stops this one if another took over
        runtime.write_heartbeat()  # Settings shows whether the worker runs (runtime.worker_status)
        due["heartbeat"] = time.monotonic() + runtime.HEARTBEAT_SECONDS
    return run_once()


def _server_loop(stop: threading.Event) -> None:
    """The server's own work, outside the learners' queue (ADR-016 §7). The first round runs at once."""
    due = {"backup": 0.0, "drive": 0.0}
    while True:
        try:
            server_round(due)
        except Exception:  # noqa: BLE001 - e.g. the database restarts: the next round tries again
            log.exception("server work failed; trying again shortly")
        if stop.wait(SERVER_WAKE_SECONDS):
            return


def server_round(due: dict[str, float]) -> None:
    """Backups, the cloud copy, expiries and removing for good every 10 minutes; each learner's cloud folder on its
    own schedule. A failure in one step is logged and the others still run."""
    from ..services import (
        alerts,
        anki_import,
        browser_check,
        chatgpt_import,
        mail,
        my_drive,
        purge,
        restore_requests,
        second_step_removal,
        sign_up,
        suspension,
        transcription,
    )

    if time.monotonic() >= due.get("mail", 0.0):
        due["mail"] = time.monotonic() + MAIL_CHECK_SECONDS
        mail.deliver()  # what the API could not send right away (services/mail.py)
    if time.monotonic() >= due["backup"]:
        due["backup"] = time.monotonic() + BACKUP_CHECK_SECONDS  # first, so a failure is not retried at once
        for step in (
            backup.run_if_due,
            cloud.copy_if_due,  # the encrypted backups to Google Drive, when connected (cloud.py)
            offsite.copy_if_due,  # weekly to Azure Blob, add-only, when set up (offsite.py)
            chatgpt_import.expire_all,
            anki_import.expire_all,  # staged Anki decks (services/anki_import.py)
            exports.expire_all,  # finished exports are kept 24 hours
            transcription.stop_deleted_now,  # transcriptions of deleted recordings (services/transcription.py)
            purge.run_due,  # deleted accounts, Recently deleted after 30 days, old write replays (services/purge.py)
            second_step_removal.run_due,  # the second step of a learner who lost everything, after 72 hours
            suspension.run_due,  # accounts the operator deletes 14 days after telling the learner
            browser_check.run_due,  # used browser checks after an hour (services/browser_check.py)
            sign_up.expire,  # sign-ups that were started and not finished (services/sign_up.py)
            mail.expire,  # sent messages after 7 days, ended codes after a day, addresses of used invitations
            restore_requests.expire_closed,  # closed restore requests after 30 days
            alerts.check_all,  # backups, disk space, transcriber: a push to the operator's phone, when set up
        ):
            try:
                step()
            except Exception:  # noqa: BLE001 - one step failing must not skip the others
                log.exception("server work step %s failed", getattr(step, "__qualname__", step))
    if time.monotonic() >= due["drive"]:
        due["drive"] = time.monotonic() + my_drive.CHECK_SECONDS
        my_drive.sync_all()  # each learner's own cloud folder copy, when connected (services/my_drive.py)
