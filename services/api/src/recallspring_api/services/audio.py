"""Audio as material (2026-12-01): playback position and speed per learner, the length the browser read, and the
transcript the learner linked (a subtitles or text file of theirs), read as timed lines.

Chapters (2026-12-02) come from one place, in this order: the learner's own (accepted or edited), the audio file's
(``ingest.waveform``), headings in the timed transcript (a line or cue starting with ``#``, or a WebVTT
``NOTE Chapter:`` before a cue). An assistant's suggestion is shown as suggested until the learner accepts it.
Nothing here decodes audio or calls a model: no speech-to-text, no chapters guessed from the sound. Listening never
changes grades, mastery or review dates.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..ingest import waveform
from ..ingest.extract import decode_text
from ..ingest.formats import decode_lenient, parse_cues
from ..ingest.storage import blob_path, render_key
from ..models import AudioChapterSet, AudioPosition, Concept, ConceptSource, Source, SourceSection, User
from .events import learning_event
from .ownership import course_alive

TRANSCRIPT_KINDS = {"subtitles", "text", "markdown"}
MAX_CUES = 20_000
MAX_DURATION = 86_400.0

# "[12:34] text", "1:02:03 Speaker: text", "(00:12) text": a time at the start of a line, as transcript exports
# (podcast apps, lecture recorders, video sites) write them.
_LINE_TIME = re.compile(r"^\s*[\[(]?(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,]\d{1,3})?[\])]?\s*[-–:]?\s*(.*)$")
_SPEAKER = re.compile(r"^([^:]{1,40}):\s+(.+)$")
# A chapter heading in a transcript: "# Title" (up to three #, then a space) at the start of a timed line or cue.
_HEADING = re.compile(r"^#{1,3}\s+(\S.*)$")
# A WebVTT comment naming the chapter of the cue after it: "NOTE Chapter: Title".
_VTT_CHAPTER = re.compile(r"^NOTE\s+Chapter:\s*(.+)$", re.IGNORECASE)
_VTT_TIMING = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->")
# The start of a transcript section: its label "05:00–10:00" (subtitles) or its first "[12:30]" time (text).
_LABEL_TIME = re.compile(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\b")
_TEXT_TIME = re.compile(r"[\[(](?:(\d{1,2}):)?(\d{1,2}):(\d{2})[\])]")
MAX_STUCK_CONCEPTS = 40


def _require_audio(source: Source) -> None:
    if source.kind != "audio":
        raise ApiError(409, "not_audio", "This file is not audio.")


def playback(db: Session, user: User, source: Source) -> dict[str, Any]:
    _require_audio(source)
    row = db.get(AudioPosition, (user.id, source.id))
    return {
        "position_seconds": row.position_seconds if row else 0.0,
        "furthest_seconds": row.furthest_seconds if row else 0.0,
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
            user_id=user.id,
            source_id=source.id,
            position_seconds=position,
            furthest_seconds=position,
            speed=speed,
            updated_at=now,
        )
        db.add(row)
    else:
        row.position_seconds, row.speed, row.updated_at = position, speed, now
        row.furthest_seconds = round(min(max(row.furthest_seconds or 0.0, position), limit), 2)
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
            if not _HEADING.match(rest) and (who := _SPEAKER.match(rest)):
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
        return {
            "source_id": None,
            "filename": None,
            "timed": False,
            "cues": [],
            "paragraphs": [],
            "notes": [],
            "concepts": [],
        }
    text, notes = _transcript_text(t)
    cues = [c for c in _all_cues(source, t, text) if not _HEADING.match(c["text"])]
    paragraphs = [] if cues else [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()][:MAX_CUES]
    return {
        "source_id": str(t.id),
        "filename": t.filename,
        "timed": bool(cues),
        "cues": cues,
        "paragraphs": paragraphs,
        "notes": notes,
        "concepts": transcript_concepts(db, source, t),
    }


def _transcript_text(t: Source) -> tuple[str, list[str]]:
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
    return text, notes


def _all_cues(source: Source, t: Source, text: str) -> list[dict[str, Any]]:
    """Every timed line or cue, headings included; ``[]`` for a transcript without times."""
    if t.kind == "subtitles":
        return [
            {"start": round(a, 2), "end": round(b, 2), "speaker": who, "text": words}
            for a, b, who, words in parse_cues(text)[:MAX_CUES]
        ]
    lines = timed_lines(text)[:MAX_CUES]
    if len(lines) >= 2 and all(lines[i][0] <= lines[i + 1][0] for i in range(len(lines) - 1)):
        last = source.duration_seconds or lines[-1][0] + 10
        ends = [lines[i + 1][0] for i in range(len(lines) - 1)] + [max(last, lines[-1][0])]
        return [
            {"start": a, "end": e, "speaker": who, "text": words}
            for (a, who, words), e in zip(lines, ends, strict=True)
        ]
    return []


def _clock(groups: tuple[str | None, ...]) -> float:
    h, m, s = groups[:3]
    return float(int(h or 0) * 3600 + int(m or 0) * 60 + int(s or 0))


def heading_starts(kind: str, text: str, cues: list[dict[str, Any]]) -> list[tuple[float, str]]:
    """Chapter starts written in the transcript: a timed line or cue whose text starts with "# ", and in subtitles a
    ``NOTE Chapter: title`` right before a cue. Ordinary speech is never taken for a chapter."""
    out = [(c["start"], m.group(1)) for c in cues if (m := _HEADING.match(c["text"]))]
    if kind == "subtitles":
        pending: str | None = None
        for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            if note := _VTT_CHAPTER.match(raw.strip()):
                pending = note.group(1)
            elif pending is not None and (timing := _VTT_TIMING.match(raw)):
                g = timing.groups()
                out.append((_clock(g) + int(g[3].ljust(3, "0")) / 1000, pending))
                pending = None
    return out


def _duration(source: Source, file_view: dict[str, Any] | None, cues: list[dict[str, Any]]) -> float | None:
    if source.duration_seconds:
        return source.duration_seconds
    if file_view and file_view.get("duration"):
        return float(file_view["duration"])
    return max((c["end"] for c in cues), default=None)


def _live_set(db: Session, source: Source, origin: str, *, lock: bool = False) -> AudioChapterSet | None:
    q = select(AudioChapterSet).where(
        AudioChapterSet.source_id == source.id,
        AudioChapterSet.user_id == source.user_id,
        AudioChapterSet.origin == origin,
        AudioChapterSet.deleted_at.is_(None),
    )
    return db.scalar(q.with_for_update() if lock else q)


def _as_starts(chapters: list[Any]) -> list[tuple[float, str]]:
    return [(float(c["start"]), str(c.get("title") or "")) for c in chapters if isinstance(c, dict) and "start" in c]


def chapter_view(db: Session, source: Source, file_view: dict[str, Any]) -> dict[str, Any]:
    """The waveform view with the chapters in force and where they come from (``yours``, ``file``, ``transcript``,
    or null without chapters), the file's or transcript's own chapters to go back to (``own_chapters``), and an
    assistant's suggestion waiting for the learner (``suggested``), if any."""
    _require_audio(source)
    file_chapters = list(file_view.get("chapters") or [])
    t = linked_transcript(db, source)
    cues: list[dict[str, Any]] = []
    text = ""
    if t is not None:
        try:
            text, _ = _transcript_text(t)
        except ApiError:
            text = ""
        cues = _all_cues(source, t, text) if text else []
    duration = _duration(source, file_view, cues)
    transcript_chapters = (
        waveform.chapters_from_starts(heading_starts(t.kind, text, cues), duration) if t is not None and text else []
    )
    mine = _live_set(db, source, "learner")
    suggestion = _live_set(db, source, "suggested")
    chapters: list[dict[str, Any]] = []
    origin: str | None = None
    if mine is not None and (own := waveform.chapters_from_starts(_as_starts(mine.chapters), duration)):
        chapters, origin = own, "yours"
    elif file_chapters:
        chapters, origin = file_chapters, "file"
    elif transcript_chapters:
        chapters, origin = transcript_chapters, "transcript"
    suggested = waveform.chapters_from_starts(_as_starts(suggestion.chapters), duration) if suggestion else []
    return {
        **file_view,
        "chapters": chapters,
        "chapters_origin": origin,
        "own_chapters": "file" if file_chapters else ("transcript" if transcript_chapters else None),
        "suggested": suggested or None,
        "suggested_by": suggestion.model_name if suggestion and suggested else None,
    }


def _clean_items(items: list[tuple[float, str]], duration: float | None) -> list[dict[str, Any]]:
    chapters = waveform.chapters_from_starts(items, duration)
    if not chapters:
        raise ApiError(
            422,
            "too_few_chapters",
            "Chapters need at least two starts at least a second apart, inside the recording.",
        )
    return [{"start": c["start"], "title": c["title"]} for c in chapters]


def _event(db: Session, user: User, source: Source, kind: str, payload: dict[str, Any], rid: str | None) -> None:
    learning_event(
        db,
        user_id=user.id,
        entity_type="source",
        entity_id=source.id,
        event_type=f"source.chapters_{kind}",
        payload=payload,
        request_id=rid,
    )


def save_chapters(
    db: Session,
    user: User,
    source: Source,
    items: list[tuple[float, str]],
    *,
    accept_suggestion: bool,
    now: datetime,
    request_id: str | None,
) -> None:
    """The learner's own chapters (accepted from a suggestion, or edited): they replace the learner's earlier set,
    which is kept soft-deleted. Accepting also closes the suggestion."""
    _require_audio(source)
    chapters = _clean_items(items, source.duration_seconds)
    old = _live_set(db, source, "learner", lock=True)
    suggestion = _live_set(db, source, "suggested", lock=True) if accept_suggestion else None
    if accept_suggestion and suggestion is None:
        raise ApiError(409, "no_suggestion", "There is no suggestion to accept any more.")
    if old is not None:
        old.deleted_at = now
    if suggestion is not None:
        suggestion.deleted_at = now
    db.flush()
    new = AudioChapterSet(
        user_id=user.id,
        source_id=source.id,
        origin="learner",
        chapters=chapters,
        accepted_from=suggestion.id if suggestion else None,
    )
    db.add(new)
    db.flush()
    _event(
        db,
        user,
        source,
        "accepted" if suggestion else "saved",
        {
            "set_id": str(new.id),
            "replaced": str(old.id) if old else None,
            "suggestion": str(suggestion.id) if suggestion else None,
            "count": len(chapters),
        },
        request_id,
    )


def reset_chapters(db: Session, user: User, source: Source, *, now: datetime, request_id: str | None) -> None:
    """Back to the file's or the transcript's chapters: the learner's set is soft-deleted (kept, audited)."""
    _require_audio(source)
    old = _live_set(db, source, "learner", lock=True)
    if old is None:
        return
    old.deleted_at = now
    db.flush()
    _event(db, user, source, "reset", {"set_id": str(old.id), "count": len(old.chapters)}, request_id)


def dismiss_suggestion(db: Session, user: User, source: Source, *, now: datetime, request_id: str | None) -> None:
    _require_audio(source)
    suggestion = _live_set(db, source, "suggested", lock=True)
    if suggestion is None:
        return
    suggestion.deleted_at = now
    db.flush()
    _event(db, user, source, "dismissed", {"set_id": str(suggestion.id)}, request_id)


def suggest_chapters(
    db: Session,
    user: User,
    source: Source,
    items: list[tuple[float, str]],
    *,
    model_name: str | None,
    now: datetime,
    request_id: str | None,
) -> dict[str, Any]:
    """An assistant's chapters, read from the timed transcript: each start moves back to the start of the transcript
    line it falls in, so a chapter never starts mid-sentence. Saved as a suggestion that replaces an earlier one;
    only the learner can accept it."""
    _require_audio(source)
    t = linked_transcript(db, source)
    if t is None:
        raise ApiError(
            409,
            "no_transcript",
            "This recording has no transcript. Chapters are suggested from its timed transcript only.",
        )
    text, _ = _transcript_text(t)
    cues = _all_cues(source, t, text)
    if len(cues) < 2:
        raise ApiError(409, "transcript_not_timed", "The transcript has no times, so chapters cannot be placed.")
    starts = [c["start"] for c in cues]
    snapped: list[tuple[float, str]] = []
    for start, title in items:
        inside = [s for s in starts if s <= start]
        snapped.append((inside[-1] if inside else starts[0], title))
    snapped.sort(key=lambda x: x[0])
    if snapped and snapped[0][0] <= starts[0]:
        snapped[0] = (0.0, snapped[0][1])
    chapters = _clean_items(snapped, _duration(source, waveform.view(render_key(source.user_id, source.sha256)), cues))
    old = _live_set(db, source, "suggested", lock=True)
    if old is not None:
        old.deleted_at = now
        db.flush()
    new = AudioChapterSet(
        user_id=user.id,
        source_id=source.id,
        origin="suggested",
        chapters=chapters,
        model_name=(model_name or "").strip()[:120] or None,
    )
    db.add(new)
    db.flush()
    _event(
        db,
        user,
        source,
        "suggested",
        {"set_id": str(new.id), "replaced": str(old.id) if old else None, "count": len(chapters)},
        request_id,
    )
    has_own = _live_set(db, source, "learner") is not None
    return {
        "suggested": chapters,
        "note": "Saved as a suggestion. The learner sees it on the recording's page and accepts, edits or dismisses "
        "it" + ("; their own chapters stay until they accept." if has_own else "."),
    }


def _section_start(section: SourceSection) -> float | None:
    if m := _LABEL_TIME.match(section.citation_label or ""):
        return _clock(m.groups())
    if m := _TEXT_TIME.search(section.text[:400]):
        return _clock(m.groups())
    return None


def transcript_concepts(db: Session, source: Source, t: Source) -> list[dict[str, Any]]:
    """The course's concepts whose evidence is in this transcript, with the part of the recording it covers
    (``start``/``end`` in seconds, null where the transcript has no times), in the order they come up."""
    sections = list(
        db.scalars(
            select(SourceSection)
            .where(SourceSection.source_id == t.id, SourceSection.source_version == t.version)
            .order_by(SourceSection.position)
        )
    )
    if not sections:
        return []
    starts = [_section_start(s) for s in sections]
    span: dict[uuid.UUID, tuple[float | None, float | None]] = {}
    for i, s in enumerate(sections):
        nxt = next((x for x in starts[i + 1 :] if x is not None), None)
        end = nxt if nxt is not None else source.duration_seconds
        span[s.id] = (starts[i], end if starts[i] is not None else None)
    rows = db.execute(
        select(Concept.id, Concept.term, ConceptSource.section_id)
        .join(ConceptSource, ConceptSource.concept_id == Concept.id)
        .where(
            ConceptSource.section_id.in_(list(span)),
            Concept.user_id == source.user_id,
            Concept.deleted_at.is_(None),
        )
    ).all()
    found: dict[uuid.UUID, dict[str, Any]] = {}
    for cid, term, section_id in rows:
        a, b = span[section_id]
        item = found.setdefault(cid, {"id": str(cid), "term": term, "start": a, "end": b})
        if a is not None and (item["start"] is None or a < item["start"]):
            item["start"] = a
        if b is not None and (item["end"] is None or b > item["end"]):
            item["end"] = b
    ordered = sorted(found.values(), key=lambda c: (c["start"] is None, c["start"] or 0, c["term"].lower()))
    return ordered[:MAX_STUCK_CONCEPTS]
