"""Audio as material (2026-12-01): playback position and speed per learner, the length the browser read, and the
transcript the learner linked (a subtitles or text file of theirs), read as timed lines.

Nothing here decodes audio or calls a model: no speech-to-text, no guessed chapters. Listening never changes grades,
mastery or review dates.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..ingest.extract import decode_text
from ..ingest.formats import decode_lenient, parse_cues
from ..ingest.storage import blob_path
from ..models import AudioPosition, Source, User
from .events import learning_event
from .ownership import course_alive

TRANSCRIPT_KINDS = {"subtitles", "text", "markdown"}
MAX_CUES = 20_000
MAX_DURATION = 86_400.0

# "[12:34] text", "1:02:03 Speaker: text", "(00:12) text": a time at the start of a line, as transcript exports
# (podcast apps, lecture recorders, video sites) write them.
_LINE_TIME = re.compile(r"^\s*[\[(]?(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,]\d{1,3})?[\])]?\s*[-–:]?\s*(.*)$")
_SPEAKER = re.compile(r"^([^:]{1,40}):\s+(.+)$")


def _require_audio(source: Source) -> None:
    if source.kind != "audio":
        raise ApiError(409, "not_audio", "This file is not audio.")


def playback(db: Session, user: User, source: Source) -> dict[str, Any]:
    _require_audio(source)
    row = db.get(AudioPosition, (user.id, source.id))
    return {
        "position_seconds": row.position_seconds if row else 0.0,
        "speed": row.speed if row else 1.0,
        "updated_at": row.updated_at.isoformat() if row else None,
        "duration_seconds": source.duration_seconds,
    }


def save_playback(
    db: Session,
    user: User,
    source: Source,
    *,
    position: float,
    speed: float,
    duration: float | None,
    now: datetime,
) -> dict[str, Any]:
    """Last write wins (the device the learner listens on now). The length is kept the first time a browser reads
    it, and corrected when a browser reads a clearly different one (a variable-bitrate MP3 is estimated at first)."""
    _require_audio(source)
    if duration is not None and 0 < duration <= MAX_DURATION:
        if source.duration_seconds is None or abs(source.duration_seconds - duration) > 1:
            source.duration_seconds = round(duration, 2)
    limit = source.duration_seconds or MAX_DURATION
    position = round(min(max(position, 0.0), limit), 2)
    row = db.get(AudioPosition, (user.id, source.id), with_for_update=True)
    if row is None:
        row = AudioPosition(
            user_id=user.id, source_id=source.id, position_seconds=position, speed=speed, updated_at=now
        )
        db.add(row)
    else:
        row.position_seconds, row.speed, row.updated_at = position, speed, now
    db.flush()
    return playback(db, user, source)


def linked_transcript(db: Session, source: Source) -> Source | None:
    if source.transcript_source_id is None:
        return None
    t = db.scalar(
        select(Source).where(
            Source.id == source.transcript_source_id,
            Source.user_id == source.user_id,
            Source.deleted_at.is_(None),
        )
    )
    return t if t is not None and course_alive(db, t.course_id) else None


def link_transcript(
    db: Session, user: User, source: Source, transcript_id: uuid.UUID | None, request_id: str | None
) -> Source | None:
    """Link (or unlink with None) a subtitles or text file of the learner's as this audio's transcript."""
    _require_audio(source)
    transcript = None
    if transcript_id is not None:
        transcript = db.scalar(
            select(Source).where(Source.id == transcript_id, Source.user_id == user.id, Source.deleted_at.is_(None))
        )
        if transcript is None or not course_alive(db, transcript.course_id):
            raise ApiError(404, "not_found", "Transcript file not found.")
        if transcript.kind not in TRANSCRIPT_KINDS:
            raise ApiError(
                422, "not_a_transcript", "A transcript is a subtitles file (.vtt, .srt) or a text file (.txt, .md)."
            )
    old = source.transcript_source_id
    source.transcript_source_id = transcript.id if transcript else None
    db.flush()
    learning_event(
        db,
        user_id=user.id,
        entity_type="source",
        entity_id=source.id,
        event_type="source.transcript_linked" if transcript else "source.transcript_unlinked",
        payload={"from": str(old) if old else None, "to": str(transcript.id) if transcript else None},
        request_id=request_id,
    )
    return transcript


def timed_lines(text: str) -> list[tuple[float, str | None, str]]:
    """(start, speaker, text) for a plain-text transcript whose lines start with a time; lines without one belong
    to the line above."""
    out: list[tuple[float, str | None, str]] = []
    start: float | None = None
    speaker: str | None = None
    words: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = _LINE_TIME.match(raw)
        if match:
            if start is not None and words:
                out.append((start, speaker, " ".join(words)))
            h, m, s, rest = match.groups()
            start = float(int(h or 0) * 3600 + int(m) * 60 + int(s))
            speaker = None
            rest = rest.strip()
            if who := _SPEAKER.match(rest):
                speaker, rest = who.group(1).strip(), who.group(2).strip()
            words = [rest] if rest else []
        elif start is not None and raw.strip():
            words.append(raw.strip())
    if start is not None and words:
        out.append((start, speaker, " ".join(words)))
    return out


def transcript_view(db: Session, source: Source) -> dict[str, Any]:
    """The linked transcript as cues ``{start, end, speaker, text}`` when it has times, else as paragraphs
    (``timed`` false: shown, but not followed while playing)."""
    _require_audio(source)
    t = linked_transcript(db, source)
    if t is None:
        return {"source_id": None, "filename": None, "timed": False, "cues": [], "paragraphs": [], "notes": []}
    path = blob_path(t.storage_key)
    if not path.is_file():
        raise ApiError(410, "original_missing", "The transcript file is no longer available.")
    data = path.read_bytes()
    notes: list[str] = []
    try:
        if t.kind == "subtitles":
            text, notes = decode_lenient(data)
        else:
            text = decode_text(data)
    except UnicodeDecodeError as exc:
        raise ApiError(422, "unsupported_encoding", "The transcript is not UTF-8.") from exc
    cues: list[dict[str, Any]] = []
    if t.kind == "subtitles":
        cues = [
            {"start": round(a, 2), "end": round(b, 2), "speaker": who, "text": words}
            for a, b, who, words in parse_cues(text)[:MAX_CUES]
        ]
    else:
        lines = timed_lines(text)[:MAX_CUES]
        if len(lines) >= 2 and all(lines[i][0] <= lines[i + 1][0] for i in range(len(lines) - 1)):
            last = source.duration_seconds or lines[-1][0] + 10
            ends = [lines[i + 1][0] for i in range(len(lines) - 1)] + [max(last, lines[-1][0])]
            cues = [
                {"start": a, "end": e, "speaker": who, "text": words}
                for (a, who, words), e in zip(lines, ends, strict=True)
            ]
    paragraphs = [] if cues else [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()][:MAX_CUES]
    return {
        "source_id": str(t.id),
        "filename": t.filename,
        "timed": bool(cues),
        "cues": cues,
        "paragraphs": paragraphs,
        "notes": notes,
    }
