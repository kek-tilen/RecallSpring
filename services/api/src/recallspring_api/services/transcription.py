"""Transcription by the server's own transcriber (2026-12-04, decision row "Transcription").

A learner asks to transcribe a recording; the worker cuts it into pieces of about three minutes at silence
(ingest/cutting.py); machines of the server's owner (nodes) ask for pieces over HTTPS with their own token, transcribe
them with faster-whisper and send the timed text back; the text is joined into a timed transcript (a new .vtt source,
origin ``transcribed``) linked to the recording. Nothing is sent to any other service and no model of a provider is
called: the nodes are the owner's own machines.

Fair turns: pieces are given out in order of how much of its own queue a learner has already had, counted in audio
seconds (fair queuing, like deficit round robin with small quanta), so a short memo is not stuck behind another
learner's three-hour lecture; one learner's recordings go in the order they were added.

Limits: a recording's length counts once against the learner's minutes for a day and the server's; pieces that do not
fit wait for a later day by themselves (days in UTC). Nodes cannot read anything but the pieces leased to them.
"""

from __future__ import annotations

import hashlib
import secrets
import shutil
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..errors import ApiError
from ..models import Course, Source, TranscriberNode, Transcription, TranscriptionPiece, User
from . import space
from .events import audit, learning_event

OPEN = ("preparing", "queued", "running")
NODE_ONLINE = timedelta(hours=1)
TOKEN_PREFIX = "rsn_"
MAX_BATCH = 16
MAX_SEGMENTS = 3000
MAX_SEGMENT_TEXT = 2000
LINES_SHOWN = 400


# ---------------------------------------------------------------- helpers


def enabled() -> bool:
    return get_settings().transcription != "off"


def today() -> date:
    return clock.now().date()  # UTC: the limits' days are server days


def piece_dir(transcription_id: uuid.UUID) -> Path:
    return get_settings().storage_dir / "transcription" / str(transcription_id)


def piece_path(piece: TranscriptionPiece) -> Path:
    return piece_dir(piece.transcription_id) / f"{piece.seq:04d}.flac"


def _length(p: TranscriptionPiece) -> float:
    return p.keep_to - p.keep_from


def online_nodes(db: Session, now: datetime) -> list[TranscriberNode]:
    return list(
        db.scalars(
            select(TranscriberNode).where(
                TranscriberNode.revoked_at.is_(None), TranscriberNode.last_seen_at >= now - NODE_ONLINE
            )
        )
    )


def _seconds_on(db: Session, day: date, user_id: uuid.UUID | None) -> float:
    stmt = select(func.coalesce(func.sum(TranscriptionPiece.keep_to - TranscriptionPiece.keep_from), 0.0)).where(
        TranscriptionPiece.day == day, TranscriptionPiece.status != "dropped"
    )
    if user_id is not None:
        stmt = stmt.where(TranscriptionPiece.user_id == user_id)
    return float(db.scalar(stmt) or 0.0)


def minutes_left_today(db: Session, user: User) -> int:
    cap = get_settings().transcription_learner_daily_minutes * 60
    return max(0, int((cap - _seconds_on(db, today(), user.id)) // 60))


def allocate_days(db: Session, user_id: uuid.UUID, lengths: list[float]) -> list[date]:
    """The day each piece counts against: the first day from today with room for it under the learner's and the
    server's daily minutes."""
    settings = get_settings()
    user_cap = settings.transcription_learner_daily_minutes * 60
    server_cap = settings.transcription_server_daily_minutes * 60
    used_user: dict[date, float] = {}
    used_server: dict[date, float] = {}
    day = today()
    out = []
    for length in lengths:
        while True:
            if day not in used_user:
                used_user[day] = _seconds_on(db, day, user_id)
                used_server[day] = _seconds_on(db, day, None)
            fits_user = used_user[day] + length <= user_cap or used_user[day] == 0
            fits_server = used_server[day] + length <= server_cap or used_server[day] == 0
            if fits_user and fits_server:
                break
            day += timedelta(days=1)
        used_user[day] += length
        used_server[day] += length
        out.append(day)
    return out


# ---------------------------------------------------------------- the learner


def _audio(db: Session, user: User, source_id: uuid.UUID) -> Source:
    source = db.get(Source, source_id)
    if source is None or source.user_id != user.id or source.deleted_at is not None:
        raise ApiError(404, "not_found", "Recording not found.")
    if source.kind != "audio":
        raise ApiError(422, "not_audio", "Only recordings can be transcribed.")
    return source


def latest(db: Session, source_id: uuid.UUID) -> Transcription | None:
    return db.scalar(
        select(Transcription)
        .where(Transcription.source_id == source_id)
        .order_by(Transcription.created_at.desc())
        .limit(1)
    )


def start(db: Session, user: User, source_id: uuid.UUID, language: str | None, request_id: str | None) -> Transcription:
    """Queue a recording: the worker cuts it, then nodes transcribe it. Refused without a node seen in the last hour
    (nothing would happen), while one is open for this recording, or when it already has a transcript."""
    from ..ingest import jobs, waveform

    if not enabled():
        raise ApiError(404, "transcription_off", "Transcription is turned off on this server.")
    source = _audio(db, user, source_id)
    if source.transcript_source_id is not None:
        raise ApiError(409, "has_transcript", "This recording already has a transcript; unlink it first.")
    if not waveform.available():
        raise ApiError(409, "no_audio_tool", "This server cannot cut recordings (ffmpeg is not installed).")
    if not online_nodes(db, clock.now()):
        raise ApiError(409, "no_transcriber", "No transcriber is running on this server right now.")
    current = latest(db, source.id)
    if current is not None and current.status in OPEN:
        raise ApiError(409, "already_transcribing", "This recording is already being transcribed.")
    # The pieces (16 kHz mono FLAC, about 1 MB a minute) take about as much as a lecture recording (ADR-016 §3).
    space.check(db, user, source.byte_size, f"Transcribing {source.filename}")
    t = Transcription(user_id=user.id, source_id=source.id, language=language, status="preparing")
    db.add(t)
    db.flush()
    jobs.enqueue(db, user_id=user.id, type=jobs.TRANSCRIBE_PREPARE, payload={"transcription_id": str(t.id)})
    learning_event(
        db,
        user_id=user.id,
        entity_type="source",
        entity_id=source.id,
        event_type="transcription.requested",
        payload={"transcription_id": str(t.id), "language": language},
        request_id=request_id,
    )
    return t


def stop(db: Session, user: User, transcription_id: uuid.UUID, request_id: str | None) -> Transcription:
    """Pieces not transcribed yet are dropped (and no longer count); the text so far is kept as the transcript."""
    t = db.get(Transcription, transcription_id, with_for_update=True)
    if t is None or t.user_id != user.id:
        raise ApiError(404, "not_found", "Transcription not found.")
    if t.status not in OPEN:
        return t
    dropped = _drop_open(db, t)
    _finish(db, t, stopped=True)
    learning_event(
        db,
        user_id=user.id,
        entity_type="source",
        entity_id=t.source_id,
        event_type="transcription.stopped",
        payload={"transcription_id": str(t.id), "pieces_dropped": dropped},
        request_id=request_id,
    )
    return t


def _drop_open(db: Session, t: Transcription) -> int:
    """Pieces not transcribed yet are dropped: they no longer count against the daily minutes."""
    dropped = 0
    for p in db.scalars(
        select(TranscriptionPiece)
        .where(TranscriptionPiece.transcription_id == t.id, TranscriptionPiece.status.in_(("queued", "leased")))
        .with_for_update()
    ):
        p.status, p.lease_until, p.node_id = "dropped", None, None
        dropped += 1
    db.flush()
    return dropped


def stop_deleted(db: Session) -> int:
    """Open transcriptions of a recording that was deleted (with its course) are stopped: their pieces are dropped
    and their audio pieces removed, instead of waiting for ever (2026-12-06). Called when a course is deleted and
    by the worker now and then. Restoring the course later does not restart them; the learner starts again."""
    gone = list(
        db.scalars(
            select(Transcription)
            .join(Source, Source.id == Transcription.source_id)
            .join(Course, Course.id == Source.course_id)
            .where(Transcription.status.in_(OPEN), or_(Source.deleted_at.is_not(None), Course.deleted_at.is_not(None)))
        )
    )
    for t in gone:
        dropped = _drop_open(db, t)
        _finish(db, t, stopped=True)
        learning_event(
            db,
            user_id=t.user_id,
            entity_type="source",
            entity_id=t.source_id,
            event_type="transcription.stopped",
            payload={"transcription_id": str(t.id), "pieces_dropped": dropped, "reason": "recording_deleted"},
            request_id=None,
        )
    return len(gone)


def stop_deleted_now() -> int:
    from ..db import new_session

    with new_session() as db:
        n = stop_deleted(db)
        db.commit()
        return n


def _kept(p: TranscriptionPiece) -> list[dict[str, Any]]:
    """A piece's segments in recording time, only those whose middle lies in its own part."""
    out = []
    for s in p.segments:
        start, end = p.start + float(s["start"]), p.start + float(s["end"])
        if p.keep_from <= (start + end) / 2 < p.keep_to:
            out.append({"start": round(start, 2), "end": round(end, 2), "text": s["text"]})
    return out


def view(db: Session, user: User, source_id: uuid.UUID) -> dict[str, Any]:
    """What the recording's page shows: whether it can be transcribed, and the latest transcription with its
    progress, the place in the queue and the lines so far (in order: a piece waits for the one before it)."""
    source = _audio(db, user, source_id)
    now = clock.now()
    nodes = online_nodes(db, now) if enabled() else []
    t = latest(db, source.id)
    body: dict[str, Any] = {
        "available": bool(nodes) and enabled(),
        "minutes_left_today": minutes_left_today(db, user),
        "daily_minutes": get_settings().transcription_learner_daily_minutes,
        "transcription": None,
    }
    if t is None:
        return body
    pieces = list(
        db.scalars(
            select(TranscriptionPiece)
            .where(TranscriptionPiece.transcription_id == t.id)
            .order_by(TranscriptionPiece.seq)
        )
    )
    counted = [p for p in pieces if p.status != "dropped"]
    done = [p for p in counted if p.status == "done"]
    lines: list[dict[str, Any]] = []
    for p in pieces:
        if p.status != "done":
            break
        lines += _kept(p)
    waiting_days = sorted({p.day for p in counted if p.status == "queued" and p.day > today()})
    ahead = 0
    if t.status in ("queued", "running") and not any(p.status in ("leased", "done") for p in pieces):
        ahead = int(
            db.scalar(
                select(func.count(func.distinct(Transcription.id))).where(
                    Transcription.status.in_(("queued", "running")),
                    Transcription.created_at < t.created_at,
                    Transcription.id != t.id,
                )
            )
            or 0
        )
    body["transcription"] = {
        "id": str(t.id),
        "status": t.status,
        "language": t.language,
        "seconds": t.seconds,
        "seconds_done": round(sum(_length(p) for p in done), 1),
        "seconds_counted": round(sum(_length(p) for p in counted), 1),
        "pieces": len(counted),
        "pieces_done": len(done),
        "failed": [
            {"start": round(p.keep_from, 1), "end": round(p.keep_to, 1), "reason": p.last_error}
            for p in counted
            if p.status == "failed"
        ],
        "recordings_ahead": ahead,
        "continues_on": waiting_days[0].isoformat() if waiting_days else None,
        "lines": lines[-LINES_SHOWN:],
        "transcript_source_id": str(t.transcript_source_id) if t.transcript_source_id else None,
        "models": t.models,
        "error": t.error,
        "created_at": t.created_at.isoformat(),
        "finished_at": t.finished_at.isoformat() if t.finished_at else None,
    }
    return body


# ---------------------------------------------------------------- the worker: cut into pieces


def prepare(transcription_id: uuid.UUID) -> None:
    """Cut the recording into pieces (outside any transaction), then queue them. Never raises: a failure is kept
    on the transcription for the learner to see. A session-level advisory lock keeps a second worker (after the job's
    lease ran out on a long recording) from cutting the same recording at the same time."""
    from sqlalchemy import text

    from ..db import new_session

    with new_session() as guard:
        key = int.from_bytes(transcription_id.bytes[:8], "big", signed=True)
        if not guard.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}):
            return
        try:
            _prepare(transcription_id)
        finally:
            guard.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            guard.commit()


def _prepare(transcription_id: uuid.UUID) -> None:
    from ..db import new_session
    from ..ingest import cutting, waveform
    from ..ingest.storage import blob_path

    with new_session() as db:
        t = db.get(Transcription, transcription_id)
        if t is None or t.status != "preparing":
            return
        source = db.get(Source, t.source_id)
        if source is None or source.deleted_at is not None:
            t.status, t.error, t.finished_at = "stopped", "recording_deleted", clock.now()
            db.commit()
            return
        original, mime = blob_path(source.storage_key), source.mime_type
    settings = get_settings()
    ffmpeg = waveform.find_ffmpeg()
    try:
        if ffmpeg is None:
            raise cutting.CutFailure("no_audio_tool")
        quiet, duration = cutting.silences(ffmpeg, original, mime, settings.transcription_prepare_timeout_seconds)
        cuts = cutting.plan_cuts(duration, quiet, cutting.TARGET, cutting.SHORTEST, cutting.LONGEST)
        planned = cutting.pieces(duration, cuts, cutting.OVERLAP)
        folder = piece_dir(transcription_id)
        for seq, (a, b, _, _) in enumerate(planned):
            cutting.cut(
                ffmpeg, original, mime, a, b, folder / f"{seq:04d}.flac", settings.audio_waveform_timeout_seconds
            )
    except cutting.CutFailure as exc:
        shutil.rmtree(piece_dir(transcription_id), ignore_errors=True)
        with new_session() as db:
            t = db.get(Transcription, transcription_id, with_for_update=True)
            if t is not None and t.status == "preparing":
                t.status, t.error, t.finished_at = "failed", exc.code, clock.now()
                db.commit()
        return
    with new_session() as db:
        t = db.get(Transcription, transcription_id, with_for_update=True)
        if t is None or t.status != "preparing":  # stopped meanwhile
            shutil.rmtree(piece_dir(transcription_id), ignore_errors=True)
            return
        days = allocate_days(db, t.user_id, [b - a for _, _, a, b in planned])
        for seq, ((a, b, keep_from, keep_to), day) in enumerate(zip(planned, days, strict=True)):
            db.add(
                TranscriptionPiece(
                    transcription_id=t.id,
                    user_id=t.user_id,
                    seq=seq,
                    start=a,
                    end=b,
                    keep_from=keep_from,
                    keep_to=keep_to,
                    day=day,
                    status="queued",
                    storage_key=f"transcription/{t.id}/{seq:04d}.flac",
                )
            )
        t.status, t.seconds = "queued", round(duration, 2)
        db.commit()


# ---------------------------------------------------------------- nodes (the server's owner)


def is_owner(db: Session, user: User) -> bool:
    """The operator manages transcriber nodes (ADR-016 §1): a node can read any learner's audio pieces."""
    from .operators import is_operator

    return is_operator(user)


def require_owner(db: Session, user: User) -> None:
    from .operators import require_operator

    require_operator(user, "transcribers")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def node_view(db: Session, node: TranscriberNode, now: datetime) -> dict[str, Any]:
    done_today = db.scalar(
        select(func.coalesce(func.sum(TranscriptionPiece.keep_to - TranscriptionPiece.keep_from), 0.0)).where(
            TranscriptionPiece.node_id == node.id,
            TranscriptionPiece.status == "done",
            TranscriptionPiece.done_at >= datetime.combine(today(), datetime.min.time(), tzinfo=now.tzinfo),
        )
    )
    return {
        "id": str(node.id),
        "name": node.name,
        "token_hint": node.token_hint,
        "model": node.model,
        "device": node.device,
        "speed": node.speed,
        "last_seen_at": node.last_seen_at.isoformat() if node.last_seen_at else None,
        "online": node.last_seen_at is not None and node.last_seen_at >= now - NODE_ONLINE,
        "seconds_today": round(float(done_today or 0.0), 1),
        "created_at": node.created_at.isoformat(),
    }


def nodes_view(db: Session, user: User) -> dict[str, Any]:
    require_owner(db, user)
    now = clock.now()
    settings = get_settings()
    nodes = db.scalars(
        select(TranscriberNode).where(TranscriberNode.revoked_at.is_(None)).order_by(TranscriberNode.created_at)
    )
    queued = db.execute(
        select(
            func.coalesce(func.sum(TranscriptionPiece.keep_to - TranscriptionPiece.keep_from), 0.0),
            func.count(func.distinct(TranscriptionPiece.user_id)),
        ).where(TranscriptionPiece.status.in_(("queued", "leased")))
    ).one()
    return {
        "enabled": enabled(),
        "nodes": [node_view(db, n, now) for n in nodes],
        "learner_daily_minutes": settings.transcription_learner_daily_minutes,
        "server_daily_minutes": settings.transcription_server_daily_minutes,
        "queue_seconds": round(float(queued[0]), 1),
        "queue_learners": int(queued[1]),
    }


def add_node(db: Session, user: User, name: str, request_id: str | None) -> tuple[TranscriberNode, str]:
    """A new node and its token, returned once (only the hash is kept)."""
    require_owner(db, user)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    node = TranscriberNode(name=name.strip(), token_hash=_hash(token), token_hint=token[-4:], created_by=user.id)
    db.add(node)
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="transcriber.added",
        target_type="transcriber_node",
        target_id=node.id,
        details={"name": node.name},
        request_id=request_id,
    )
    return node, token


def remove_node(db: Session, user: User, node_id: uuid.UUID, request_id: str | None) -> None:
    """Revoke the node's token at once; its leased pieces go back to the queue."""
    require_owner(db, user)
    node = db.get(TranscriberNode, node_id, with_for_update=True)
    if node is None or node.revoked_at is not None:
        raise ApiError(404, "not_found", "Transcriber not found.")
    node.revoked_at = clock.now()
    returned = 0
    for p in db.scalars(
        select(TranscriptionPiece)
        .where(TranscriptionPiece.node_id == node.id, TranscriptionPiece.status == "leased")
        .with_for_update()
    ):
        p.status, p.node_id, p.lease_until = "queued", None, None
        returned += 1
    audit(
        db,
        actor_id=user.id,
        action="transcriber.removed",
        target_type="transcriber_node",
        target_id=node.id,
        details={"name": node.name, "pieces_returned": returned},
        request_id=request_id,
    )


def node_for_token(db: Session, token: str | None) -> TranscriberNode:
    if not token or not token.startswith(TOKEN_PREFIX):
        raise ApiError(401, "not_authenticated", "A transcriber token is needed.")
    node = db.scalar(select(TranscriberNode).where(TranscriberNode.token_hash == _hash(token)))
    if node is None or node.revoked_at is not None:
        raise ApiError(401, "not_authenticated", "This transcriber token is not valid.")
    return node


# ---------------------------------------------------------------- nodes: lease, heartbeat, result, fail


def _expire_leases(db: Session, now: datetime) -> None:
    """Leases that ran out (the node went away): back to the queue, or failed after the last try."""
    max_tries = get_settings().transcription_max_tries
    for p in db.scalars(
        select(TranscriptionPiece)
        .where(TranscriptionPiece.status == "leased", TranscriptionPiece.lease_until < now)
        .with_for_update(skip_locked=True)
    ):
        p.node_id, p.lease_until = None, None
        if p.tries >= max_tries:
            p.status, p.last_error = "failed", "node_lost"
            db.flush()
            _maybe_finish(db, p.transcription_id)
        else:
            p.status, p.last_error = "queued", "node_lost"
    db.flush()  # sessions do not autoflush: the queue below must see these


def fair_order(rows: list[tuple[uuid.UUID, uuid.UUID, datetime, int, float]]) -> list[uuid.UUID]:
    """Piece ids in the order they are given out. ``rows``: (piece id, learner, recording queued at, seq, seconds).
    Each piece's place is the audio its learner has queued before it (fair queuing by audio seconds); ties go to the
    recording queued first."""
    per_user: dict[uuid.UUID, list[tuple[datetime, int, uuid.UUID, float]]] = defaultdict(list)
    for pid, uid, created, seq, seconds in rows:
        per_user[uid].append((created, seq, pid, seconds))
    keyed = []
    for items in per_user.values():
        before = 0.0
        for created, seq, pid, seconds in sorted(items):
            keyed.append((before, created, seq, pid))
            before += seconds
    return [pid for *_, pid in sorted(keyed, key=lambda k: (k[0], k[1], k[2]))]


def lease(
    db: Session, node: TranscriberNode, *, batch: int, model: str | None, device: str | None, speed: float | None
) -> list[TranscriptionPiece]:
    now = clock.now()
    node.last_seen_at = now
    node.model, node.device = model or node.model, device or node.device
    if speed is not None:
        node.speed = speed
    _expire_leases(db, now)
    if not enabled():
        return []
    rows = db.execute(
        select(
            TranscriptionPiece.id,
            TranscriptionPiece.user_id,
            Transcription.created_at,
            TranscriptionPiece.seq,
            TranscriptionPiece.keep_to - TranscriptionPiece.keep_from,
        )
        .join(Transcription, Transcription.id == TranscriptionPiece.transcription_id)
        .join(Source, Source.id == Transcription.source_id)
        .where(
            TranscriptionPiece.status == "queued",
            TranscriptionPiece.day <= today(),
            Transcription.status.in_(("queued", "running")),
            Source.deleted_at.is_(None),
        )
    ).all()
    order = fair_order([tuple(r) for r in rows])[: max(1, min(batch, MAX_BATCH)) * 2]
    if not order:
        return []
    locked = {
        p.id: p
        for p in db.scalars(
            select(TranscriptionPiece)
            .where(TranscriptionPiece.id.in_(order), TranscriptionPiece.status == "queued")
            .with_for_update(skip_locked=True)
        )
    }
    chosen = [locked[pid] for pid in order if pid in locked][: max(1, min(batch, MAX_BATCH))]
    until = now + timedelta(seconds=get_settings().transcription_lease_seconds)
    for p in chosen:
        p.status, p.node_id, p.lease_until, p.tries = "leased", node.id, until, p.tries + 1
        t = db.get(Transcription, p.transcription_id, with_for_update=True)
        if t is not None and t.status == "queued":
            t.status = "running"
    return chosen


def lease_view(db: Session, p: TranscriptionPiece) -> dict[str, Any]:
    t = db.get(Transcription, p.transcription_id)
    return {
        "id": str(p.id),
        "seconds": round(p.end - p.start, 3),
        "language": t.language if t else None,
        "lease_until": p.lease_until.isoformat() if p.lease_until else None,
        "audio": f"/transcriber/pieces/{p.id}/audio",
    }


def _leased_piece(db: Session, node: TranscriberNode, piece_id: uuid.UUID) -> TranscriptionPiece | None:
    p = db.get(TranscriptionPiece, piece_id, with_for_update=True)
    if p is None or p.node_id != node.id or p.status != "leased":
        return None
    return p


def audio_path(db: Session, node: TranscriberNode, piece_id: uuid.UUID) -> Path:
    p = db.get(TranscriptionPiece, piece_id)
    if p is None or p.node_id != node.id or p.status != "leased":
        raise ApiError(404, "not_found", "This piece is not leased to this transcriber.")
    path = piece_path(p)
    if not path.is_file():
        raise ApiError(410, "piece_missing", "The audio of this piece is no longer available.")
    return path


def heartbeat(db: Session, node: TranscriberNode, piece_ids: list[uuid.UUID]) -> list[str]:
    """Keep the leases of the pieces still being transcribed; returns those no longer this node's (to drop)."""
    now = clock.now()
    node.last_seen_at = now
    until = now + timedelta(seconds=get_settings().transcription_lease_seconds)
    lost = []
    for pid in piece_ids:
        p = _leased_piece(db, node, pid)
        if p is None:
            lost.append(str(pid))
        else:
            p.lease_until = until
    return lost


def submit(
    db: Session,
    node: TranscriberNode,
    piece_id: uuid.UUID,
    segments: list[dict[str, Any]],
    language: str | None,
    model: str | None,
) -> bool:
    """Store a piece's timed text. False when the piece is no longer this node's (stopped, or given to another
    node after the lease ran out): the text is ignored."""
    node.last_seen_at = clock.now()
    p = _leased_piece(db, node, piece_id)
    if p is None:
        return False
    length = p.end - p.start
    clean = []
    for s in segments[:MAX_SEGMENTS]:
        start, end = max(0.0, float(s["start"])), min(length + 1, float(s["end"]))
        text = " ".join(str(s["text"]).split())[:MAX_SEGMENT_TEXT]
        if text and end > start:
            clean.append({"start": round(start, 2), "end": round(end, 2), "text": text})
    p.segments, p.language, p.model = clean, language, model or node.model
    p.status, p.lease_until, p.done_at, p.last_error = "done", None, clock.now(), None
    piece_path(p).unlink(missing_ok=True)
    db.flush()
    _maybe_finish(db, p.transcription_id)
    return True


def fail(db: Session, node: TranscriberNode, piece_id: uuid.UUID, reason: str) -> bool:
    node.last_seen_at = clock.now()
    p = _leased_piece(db, node, piece_id)
    if p is None:
        return False
    p.node_id, p.lease_until, p.last_error = None, None, reason[:60]
    if p.tries >= get_settings().transcription_max_tries:
        p.status = "failed"
        db.flush()
        _maybe_finish(db, p.transcription_id)
    else:
        p.status = "queued"
    return True


# ---------------------------------------------------------------- joining the text


def _maybe_finish(db: Session, transcription_id: uuid.UUID) -> None:
    t = db.get(Transcription, transcription_id, with_for_update=True)
    if t is None or t.status not in ("queued", "running"):
        return
    still = db.scalar(
        select(func.count()).where(
            TranscriptionPiece.transcription_id == t.id, TranscriptionPiece.status.in_(("queued", "leased"))
        )
    )
    if not still:
        _finish(db, t, stopped=False)


def _clock(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def to_vtt(lines: list[dict[str, Any]], note: str) -> str:
    out = ["WEBVTT", "", f"NOTE {note}", ""]
    for line in lines:
        text = line["text"].replace("-->", "->")
        out += [f"{_clock(line['start'])} --> {_clock(max(line['end'], line['start'] + 0.01))}", text, ""]
    return "\n".join(out)


def _finish(db: Session, t: Transcription, *, stopped: bool) -> None:
    """Join the done pieces into a .vtt transcript linked to the recording (if it has none by now)."""
    from ..ingest.storage import sanitize_filename, spool_bytes
    from .sources import create_source

    pieces = list(
        db.scalars(
            select(TranscriptionPiece)
            .where(TranscriptionPiece.transcription_id == t.id)
            .order_by(TranscriptionPiece.seq)
        )
    )
    done = [p for p in pieces if p.status == "done"]
    t.models = sorted({p.model for p in done if p.model})
    t.finished_at = clock.now()
    shutil.rmtree(piece_dir(t.id), ignore_errors=True)
    source = db.get(Source, t.source_id, with_for_update=True)
    course = db.get(Course, source.course_id) if source else None
    if not done or source is None or source.deleted_at is not None or course is None or course.deleted_at:
        t.status = "stopped" if stopped else "failed"
        gone = source is None or source.deleted_at is not None or course is None or course.deleted_at is not None
        t.error = t.error or ("recording_deleted" if gone else "nothing_transcribed")
        return
    lines = [line for p in done for line in _kept(p)]
    models = ", ".join(t.models) or "unknown model"
    note = f"Transcribed by RecallSpring (faster-whisper {models}). It may contain mistakes."
    tmp, sha256, size = spool_bytes(to_vtt(lines, note).encode("utf-8"))
    stem = source.filename.rsplit(".", 1)[0] if "." in source.filename else source.filename
    user = db.get(User, t.user_id)
    assert user is not None
    try:
        transcript = create_source(
            db,
            user=user,
            course_id=source.course_id,
            tmp=tmp,
            sha256=sha256,
            size=size,
            filename=sanitize_filename(f"{stem[:200]} (transcript).vtt"),
            kind="subtitles",
            mime="text/vtt",
            origin="transcribed",
            request_id=None,
            folder_id=source.folder_id,
        )
    except ApiError as exc:  # e.g. the learner's storage is full: say so on the transcription
        t.status, t.error = "failed", exc.code[:60]
        return
    t.transcript_source_id = transcript.id
    if source.transcript_source_id is None:
        source.transcript_source_id = transcript.id
    t.status = "stopped" if stopped else "done"
    learning_event(
        db,
        user_id=t.user_id,
        entity_type="source",
        entity_id=source.id,
        event_type="transcription.finished",
        payload={
            "transcription_id": str(t.id),
            "transcript_id": str(transcript.id),
            "pieces_done": len(done),
            "pieces_failed": sum(1 for p in pieces if p.status == "failed"),
            "models": t.models,
            "stopped": stopped,
        },
        request_id=None,
    )
