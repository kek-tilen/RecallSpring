"""PostgreSQL job queue and worker for deterministic background work (never model calls).

Jobs are claimed with ``FOR UPDATE SKIP LOCKED`` and a lease, processed outside any transaction, then
finalized in a new transaction. Unexpected failures retry with backoff up to ``job_max_attempts``.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import backup, clock, cloud, runtime
from ..config import get_settings
from ..db import new_session
from ..models import Job, Source, SourceSection
from ..services import exports
from ..services.events import learning_event
from ..services.exports import MAKE_EXPORT
from . import extract as extractor
from . import pages, waveform
from .storage import blob_path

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


def _next_job(db: Session, now: Any) -> Job | None:
    return db.scalar(
        select(Job)
        .where(
            or_(
                (Job.state == "queued") & (Job.run_after <= now),
                (Job.state == "running") & (Job.locked_until < now),  # lease expired: worker died
            )
        )
        .order_by(Job.run_after, Job.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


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
    return source.kind, source.sha256, blob_path(source.storage_key)


def _start_waveform(db: Session, job: Job) -> tuple[uuid.UUID, str, Path, str] | None:
    source = db.get(Source, uuid.UUID(job.payload["source_id"]))
    if source is None or source.deleted_at is not None or source.kind != "audio":
        return None
    return source.id, source.sha256, blob_path(source.storage_key), source.mime_type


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
        if to_cut is not None:  # the outcome is kept on the transcription (services/transcription.py)
            from ..services import transcription

            transcription.prepare(uuid.UUID(to_cut))
        if export_id is not None:  # an export reports its own outcome on its row (services/exports.py)
            exports.build(uuid.UUID(export_id))
        if render is not None:  # the outcome is kept next to the pages (pages.py), so it never fails the job
            pages.prepare(*render)
        if audio is not None:  # likewise kept with the waveform (waveform.py); the exact length goes on the source
            _finish_waveform(audio[0], waveform.prepare(*audio[1:]))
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


def run_worker(poll_seconds: float = 2.0, should_stop: Callable[[], bool] = lambda: False) -> None:
    """Process jobs and write a heartbeat every 30 seconds (runtime.py); every 10 minutes also make a backup when
    one is due (backup.py) and remove staged imports past their retention (chatgpt_import.py). Nothing that goes
    wrong in one round stops the worker: it is logged and the next round starts (2026-12-06)."""
    log.info("worker started")
    due = {"heartbeat": 0.0, "backup": 0.0, "drive": 0.0}
    while not should_stop():
        try:
            busy = _round(due)
        except Exception:  # noqa: BLE001 - e.g. the database restarts: log, wait a little, go on
            log.exception("worker round failed; trying again shortly")
            time.sleep(max(poll_seconds, 5.0))
            continue
        if not busy:
            time.sleep(poll_seconds)


def _round(due: dict[str, float]) -> bool:
    """The heartbeat and the periodic work when due, then at most one job. Returns whether a job was done."""
    from ..services import anki_import, chatgpt_import, my_drive, purge, transcription

    if time.monotonic() >= due["heartbeat"]:
        runtime.write_heartbeat()  # Settings shows whether the worker runs (runtime.worker_status)
        due["heartbeat"] = time.monotonic() + runtime.HEARTBEAT_SECONDS
    if time.monotonic() >= due["backup"]:
        due["backup"] = time.monotonic() + BACKUP_CHECK_SECONDS  # first, so a failure is not retried at once
        backup.run_if_due()
        cloud.copy_if_due()  # the encrypted backups to Google Drive, when connected (cloud.py)
        chatgpt_import.expire_all()
        anki_import.expire_all()  # staged Anki decks (services/anki_import.py)
        exports.expire_all()  # finished exports are kept 24 hours
        transcription.stop_deleted_now()  # transcriptions of deleted recordings (services/transcription.py)
        purge.run_due()  # deleted accounts, Recently deleted after 30 days, old write replays (services/purge.py)
    if time.monotonic() >= due["drive"]:
        due["drive"] = time.monotonic() + my_drive.CHECK_SECONDS
        my_drive.sync_all()  # each learner's own cloud folder copy, when connected (services/my_drive.py)
    return run_once()
