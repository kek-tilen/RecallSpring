"""Audio as material (2026-12-01): upload with magic checks, inline streaming with byte ranges, playback position
and speed shared by devices, and a transcript the learner links (subtitles or timed text)."""

from __future__ import annotations

import itertools
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from recallspring_api.db import new_session
from recallspring_api.ingest import waveform
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.models import AudioChapterSet, Job, LearningEvent
from recallspring_api.services.audio import timed_lines

from .conftest import Api

_COURSES = itertools.count(1)

MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + bytes(range(256)) * 40
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 2000
M4A = b"\x00\x00\x00\x20ftypM4A \x00\x00\x02\x00" + b"\x00" * 2000
OGG = b"OggS\x00\x02" + b"\x00" * 2000

VTT = (
    b"WEBVTT\n\n"
    b"00:00:00.000 --> 00:00:04.000\n<v Lecturer>Welcome to the lecture.\n\n"
    b"00:00:04.000 --> 00:00:09.500\nToday: normal forms.\n"
)
TIMED_TXT = b"[0:00] Host: Hello and welcome.\nWe start with keys.\n[1:05] Guest: A key identifies a row.\n"


def course(api: Api) -> str:
    return api.post("/courses", {"title": f"Audio course {next(_COURSES)}"}).json()["id"]


def upload(api: Api, course_id: str, filename: str, content: bytes) -> dict[str, Any]:
    r = api.upload(course_id, filename, content)
    assert r.status_code == 201, r.json()
    return r.json()


def test_audio_upload_is_ready_without_extraction(owner_api: Api) -> None:
    cid = course(owner_api)
    for name, content, mime in (
        ("lecture.mp3", MP3, "audio/mpeg"),
        ("lecture.wav", WAV, "audio/wav"),
        ("overview.m4a", M4A, "audio/mp4"),
        ("talk.opus", OGG, "audio/ogg"),
    ):
        s = upload(owner_api, cid, name, content)
        assert (s["kind"], s["mime_type"], s["parse_state"]) == ("audio", mime, "ready")
        assert s["parse_notes"] == ["audio"] and s["parse_message"] is None
        assert s["duration_seconds"] is None and s["transcript_source_id"] is None
    with new_session() as db:
        assert db.scalar(select(Job).where(Job.type == "extract_source")) is None
    limits = owner_api.get("/sources/limits").json()
    assert ".mp3" in limits["extensions"]["audio"] and ".m4a" in limits["extensions"]["audio"]


def test_audio_content_must_match_extension(owner_api: Api) -> None:
    cid = course(owner_api)
    for name, content in (("fake.mp3", b"hello, not audio"), ("fake.m4a", MP3), ("fake.wav", OGG)):
        r = owner_api.upload(cid, name, content)
        assert r.status_code == 415 and r.json()["code"] == "content_does_not_match_type"


def test_stream_is_inline_with_ranges_and_only_for_audio(owner_api: Api) -> None:
    cid = course(owner_api)
    s = upload(owner_api, cid, "lecture.mp3", MP3)
    full = owner_api.get(f"/sources/{s['id']}/audio")
    assert full.status_code == 200 and full.content == MP3
    assert full.headers["content-type"] == "audio/mpeg"
    assert full.headers["content-disposition"].startswith("inline")
    assert full.headers["x-content-type-options"] == "nosniff"
    assert full.headers["accept-ranges"] == "bytes"
    part = owner_api.client.get(f"/api/v1/sources/{s['id']}/audio", headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == MP3[10:20]
    assert part.headers["content-range"] == f"bytes 10-19/{len(MP3)}"
    text = owner_api.paste(cid, "# Notes\n\nPlain text.").json()
    r = owner_api.get(f"/sources/{text['id']}/audio")
    assert r.status_code == 409 and r.json()["code"] == "not_audio"


def test_playback_position_speed_and_length(owner_api: Api) -> None:
    s = upload(owner_api, course(owner_api), "lecture.mp3", MP3)
    start = owner_api.get(f"/sources/{s['id']}/playback").json()
    assert start["position_seconds"] == 0 and start["speed"] == 1 and start["updated_at"] is None
    saved = owner_api.put(
        f"/sources/{s['id']}/playback", {"position_seconds": 61.234, "speed": 1.5, "duration_seconds": 2723.4}
    )
    assert saved.status_code == 200, saved.json()
    view = owner_api.get(f"/sources/{s['id']}/playback").json()
    assert (view["position_seconds"], view["speed"], view["duration_seconds"]) == (61.23, 1.5, 2723.4)
    assert owner_api.get(f"/sources/{s['id']}").json()["duration_seconds"] == 2723.4
    # A position past the end is kept at the end; an unknown speed is refused.
    owner_api.put(f"/sources/{s['id']}/playback", {"position_seconds": 9999, "speed": 1})
    assert owner_api.get(f"/sources/{s['id']}/playback").json()["position_seconds"] == 2723.4
    bad = owner_api.put(f"/sources/{s['id']}/playback", {"position_seconds": 1, "speed": 7})
    assert bad.status_code == 422
    # Listening is not learning evidence: nothing is logged per save.
    with new_session() as db:
        events = db.scalars(select(LearningEvent.event_type).where(LearningEvent.entity_id == uuid.UUID(s["id"]))).all()
    assert list(events) == ["source.added"]


def test_link_subtitles_transcript_as_timed_cues(owner_api: Api) -> None:
    cid = course(owner_api)
    audio = upload(owner_api, cid, "lecture.mp3", MP3)
    vtt = upload(owner_api, cid, "lecture.vtt", VTT)
    run_pending()
    empty = owner_api.get(f"/sources/{audio['id']}/transcript").json()
    assert empty["source_id"] is None and empty["cues"] == []
    linked = owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": vtt["id"]})
    assert linked.status_code == 200 and linked.json()["transcript_source_id"] == vtt["id"]
    t = owner_api.get(f"/sources/{audio['id']}/transcript").json()
    assert t["timed"] is True and t["filename"] == "lecture.vtt"
    assert t["cues"] == [
        {"start": 0.0, "end": 4.0, "speaker": "Lecturer", "text": "Welcome to the lecture."},
        {"start": 4.0, "end": 9.5, "speaker": None, "text": "Today: normal forms."},
    ]
    with new_session() as db:
        events = db.scalars(
            select(LearningEvent.event_type).where(LearningEvent.entity_id == uuid.UUID(audio["id"]))
        ).all()
    assert "source.transcript_linked" in events
    # Unlinking, and a deleted transcript is no longer shown.
    owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": None})
    assert owner_api.get(f"/sources/{audio['id']}").json()["transcript_source_id"] is None


def test_timed_text_transcript_and_untimed_paragraphs(owner_api: Api) -> None:
    cid = course(owner_api)
    audio = upload(owner_api, cid, "podcast.m4a", M4A)
    owner_api.put(f"/sources/{audio['id']}/playback", {"position_seconds": 0, "speed": 1, "duration_seconds": 120})
    txt = upload(owner_api, cid, "podcast.txt", TIMED_TXT)
    owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": txt["id"]})
    t = owner_api.get(f"/sources/{audio['id']}/transcript").json()
    assert t["timed"] is True
    assert t["cues"] == [
        {"start": 0.0, "end": 65.0, "speaker": "Host", "text": "Hello and welcome. We start with keys."},
        {"start": 65.0, "end": 120.0, "speaker": "Guest", "text": "A key identifies a row."},
    ]
    plain = upload(owner_api, cid, "notes.txt", b"First paragraph.\n\nSecond paragraph.\n")
    owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": plain["id"]})
    t = owner_api.get(f"/sources/{audio['id']}/transcript").json()
    assert t["timed"] is False and t["paragraphs"] == ["First paragraph.", "Second paragraph."]


def test_transcript_must_be_text_and_the_learners_own(owner_api: Api, client: Any) -> None:
    cid = course(owner_api)
    audio = upload(owner_api, cid, "lecture.mp3", MP3)
    other_audio = upload(owner_api, cid, "second.mp3", MP3 + b"x")
    r = owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": other_audio["id"]})
    assert r.status_code == 422 and r.json()["code"] == "not_a_transcript"
    r = owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": audio["id"]})
    assert r.status_code == 422
    missing = "00000000-0000-4000-8000-000000000000"
    r = owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": missing})
    assert r.status_code == 404


def test_timed_lines_parser() -> None:
    assert timed_lines("(00:12) one\n1:02:03 - two\nno time here\n") == [
        (12.0, None, "one"),
        (3723.0, None, "two no time here"),
    ]
    assert timed_lines("Just text\nwithout times") == []


def test_connector_lists_audio_with_length_and_transcript(owner_api: Api, conn: Any) -> None:
    cid = course(owner_api)
    audio = upload(owner_api, cid, "lecture.mp3", MP3)
    vtt = upload(owner_api, cid, "lecture.vtt", VTT)
    run_pending()
    status = conn.get(f"/sources/{audio['id']}").json()
    assert status["transcript_source_id"] is None and "without a transcript" in status["how_to_read"]
    owner_api.put(f"/sources/{audio['id']}/playback", {"position_seconds": 0, "speed": 1, "duration_seconds": 600})
    owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": vtt["id"]})
    status = conn.get(f"/sources/{audio['id']}").json()
    assert status["transcript_source_id"] == vtt["id"] and "cite them by time" in status["how_to_read"]
    rows = {s["filename"]: s for s in conn.get(f"/courses/{cid}/outline").json()["sources"]}
    assert rows["lecture.mp3"]["duration_seconds"] == 600
    assert rows["lecture.mp3"]["transcript_source_id"] == vtt["id"]
    assert "duration_seconds" not in rows["lecture.vtt"]
    assert "duration_seconds" not in conn.get(f"/sources/{vtt['id']}").json()


# ---------------------------------------------------------------- waveform (step 2)


def _tone_wav(seconds: int, rate: int = 8000) -> bytes:
    import io
    import math
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(seconds * rate):
            loud = 0.9 if (i // rate) % 2 == 0 else 0.1  # loud and quiet seconds in turn
            value = int(32767 * loud * math.sin(2 * math.pi * 440 * i / rate))
            frames += value.to_bytes(2, "little", signed=True)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def test_peaks_from_slices_scale_and_length() -> None:
    from recallspring_api.ingest.waveform import peaks_from_slices

    peaks = peaks_from_slices([100] * 100 + [25] * 100, bars=8)
    assert len(peaks) == 8 and max(peaks) == 100 and min(peaks) == 50  # square root: a quarter as loud is half as tall
    assert peaks_from_slices([], bars=8) == []
    assert len(peaks_from_slices([5, 9], bars=400)) == 400  # short files repeat slices instead of failing


@pytest.mark.skipif(not waveform.available(), reason="ffmpeg is not installed")
def test_waveform_and_exact_length_from_ffmpeg(owner_api: Api) -> None:
    s = upload(owner_api, course(owner_api), "tone.wav", _tone_wav(6))
    assert owner_api.get(f"/sources/{s['id']}/waveform").json()["state"] == "preparing"
    run_pending()
    view = owner_api.get(f"/sources/{s['id']}/waveform").json()
    assert view["state"] == "ready" and len(view["peaks"]) == 400 and view["duration"] == 6.0
    assert view["peaks"][10] > 80 and view["peaks"][80] < 50  # first second loud, second quiet
    assert owner_api.get(f"/sources/{s['id']}").json()["duration_seconds"] == 6.0
    assert view["chapters"] == []  # a WAV has none


def test_chapters_from_ffmetadata_are_cleaned() -> None:
    from recallspring_api.ingest.waveform import parse_chapters

    text = (
        ";FFMETADATA1\ntitle=Whole file\n[STREAM]\nlanguage=und\n"
        "[CHAPTER]\nTIMEBASE=1/44100\nSTART=88200\nEND=220500\ntitle=Second \\= main\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Intro\\; part\x07 one\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=5000\nEND=5200\ntitle=Too short\n"
        "[CHAPTER]\nTIMEBASE=1/0\nSTART=1\nEND=2\ntitle=Broken\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=6000\nEND=99000\n"
    )
    assert parse_chapters(text, duration=9.0) == [
        {"start": 0.0, "end": 2.0, "title": "Intro; part one"},
        {"start": 2.0, "end": 5.0, "title": "Second = main"},
        {"start": 6.0, "end": 9.0, "title": "Chapter 3"},
    ]
    one = "[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=60\ntitle=All\n"
    assert parse_chapters(one) == []  # one chapter over everything is no chapters


@pytest.mark.skipif(not waveform.available(), reason="ffmpeg is not installed")
def test_chapters_stored_in_an_m4a_reach_the_player(owner_api: Api, tmp_path: Path) -> None:
    import subprocess

    meta = tmp_path / "chapters.txt"
    meta.write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Intro\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=2000\nEND=4000\ntitle=Main part\n",
        encoding="utf-8",
    )
    out = tmp_path / "talk.m4a"
    tool = waveform.find_ffmpeg()
    assert tool is not None
    subprocess.run(  # noqa: S603 - test fixture made by the local ffmpeg
        [
            tool,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-i",
            str(meta),
            "-map_metadata",
            "1",
            "-map_chapters",
            "1",
            "-c:a",
            "aac",
            str(out),
        ],
        check=True,
    )
    s = upload(owner_api, course(owner_api), "talk.m4a", out.read_bytes())
    run_pending()
    view = owner_api.get(f"/sources/{s['id']}/waveform").json()
    assert view["state"] == "ready"
    assert [c["title"] for c in view["chapters"]] == ["Intro", "Main part"]
    assert view["chapters"][0]["start"] == 0.0 and 1.9 < view["chapters"][1]["start"] < 2.1


@pytest.mark.skipif(not waveform.available(), reason="ffmpeg is not installed")
def test_undecodable_audio_falls_back_to_an_even_bar(owner_api: Api) -> None:
    s = upload(owner_api, course(owner_api), "broken.mp3", MP3)
    run_pending()
    assert owner_api.get(f"/sources/{s['id']}/waveform").json() == {
        "state": "unavailable",
        "peaks": [],
        "duration": None,
        "chapters": [],
        "chapters_origin": None,
        "own_chapters": None,
        "suggested": None,
        "suggested_by": None,
    }


def test_waveform_unavailable_without_ffmpeg(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(waveform, "find_ffmpeg", lambda: None)
    s = upload(owner_api, course(owner_api), "lecture.mp3", MP3 + b"nf")
    assert owner_api.get(f"/sources/{s['id']}/waveform").json()["state"] == "unavailable"
    with new_session() as db:
        assert db.scalar(select(Job).where(Job.type == "audio_waveform")) is None


# ---------------------------------------------------------------- chapters and Check what stuck (step 3)


def _vtt_with_headings() -> bytes:
    def ts(t: int) -> str:
        return f"00:{t // 60:02d}:{t % 60:02d}.000"

    texts = {0: "# Keys", 300: "# Normal forms"}
    lines = ["WEBVTT", ""]
    for t in range(0, 720, 60):
        if t == 480:
            lines += ["NOTE Chapter: A worked example", ""]
        lines += [f"{ts(t)} --> {ts(t + 60)}", texts.get(t, f"Talking at second {t}."), ""]
    return "\n".join(lines).encode()


def _audio_with_transcript(api: Api, transcript: bytes = b"", name: str = "lecture.vtt") -> tuple[str, str, str]:
    cid = course(api)
    audio = upload(api, cid, "lecture.mp3", MP3 + uuid.uuid4().bytes)
    api.put(f"/sources/{audio['id']}/playback", {"position_seconds": 0, "speed": 1, "duration_seconds": 720})
    t = upload(api, cid, name, transcript or _vtt_with_headings())
    run_pending()
    assert api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": t["id"]}).status_code == 200
    return cid, audio["id"], t["id"]


def test_chapters_from_transcript_headings(owner_api: Api) -> None:
    _, aid, _ = _audio_with_transcript(owner_api)
    view = owner_api.get(f"/sources/{aid}/waveform").json()
    assert view["chapters_origin"] == "transcript" and view["own_chapters"] == "transcript"
    assert [(c["start"], c["end"], c["title"]) for c in view["chapters"]] == [
        (0.0, 300.0, "Keys"),
        (300.0, 480.0, "Normal forms"),
        (480.0, 720.0, "A worked example"),
    ]
    # Heading cues are chapter titles only, not transcript lines.
    texts = [c["text"] for c in owner_api.get(f"/sources/{aid}/transcript").json()["cues"]]
    assert "# Keys" not in texts and "Talking at second 60." in texts
    # A timed text transcript: "[m:ss] # Title"; a heading is never taken for a speaker.
    txt = b"[0:00] # Intro: why\n[0:00] Hello.\n[1:00] # Keys\n[1:05] Host: A key identifies a row.\n"
    _, aid2, _ = _audio_with_transcript(owner_api, txt, "podcast.txt")
    view = owner_api.get(f"/sources/{aid2}/waveform").json()
    assert [(c["start"], c["title"]) for c in view["chapters"]] == [(0.0, "Intro: why"), (60.0, "Keys")]


def test_suggested_chapters_are_accepted_edited_and_reset_by_the_learner(owner_api: Api, conn: Any) -> None:
    _, aid, _ = _audio_with_transcript(owner_api)
    path = f"/sources/{aid}/chapters/suggestion"
    r = conn.post(path, {"chapters": [{"start": 5, "title": "Start"}, {"start": 330.5, "title": "Forms\x07 "}]})
    assert r.status_code == 200, r.json()
    # Snapped to the start of the transcript line each falls in; the first to 0; titles cleaned.
    assert r.json()["suggested"] == [{"start": 0.0, "title": "Start"}, {"start": 300.0, "title": "Forms"}]
    view = owner_api.get(f"/sources/{aid}/waveform").json()
    assert view["chapters_origin"] == "transcript" and view["suggested_by"]
    assert [c["title"] for c in view["suggested"]] == ["Start", "Forms"]
    # Accepting (edited) makes them the learner's and closes the suggestion.
    edited = [{"start": 0, "title": "Start"}, {"start": 300, "title": "2NF and 3NF"}]
    accepted = owner_api.put(f"/sources/{aid}/chapters", {"chapters": edited, "accept_suggestion": True})
    assert accepted.status_code == 200, accepted.json()
    body = accepted.json()
    assert body["chapters_origin"] == "yours" and body["suggested"] is None
    assert [c["title"] for c in body["chapters"]] == ["Start", "2NF and 3NF"]
    again = owner_api.put(f"/sources/{aid}/chapters", {"chapters": edited, "accept_suggestion": True})
    assert again.status_code == 409 and again.json()["code"] == "no_suggestion"
    # Editing again replaces the set; the old one is kept soft-deleted.
    owner_api.put(f"/sources/{aid}/chapters", {"chapters": [{"start": 0, "title": "A"}, {"start": 61.5, "title": "B"}]})
    with new_session() as db:
        rows = db.scalars(select(AudioChapterSet).where(AudioChapterSet.source_id == uuid.UUID(aid))).all()
        events = db.scalars(select(LearningEvent.event_type).where(LearningEvent.entity_id == uuid.UUID(aid))).all()
    assert sorted((r.origin, r.deleted_at is None) for r in rows) == [
        ("learner", False),
        ("learner", True),
        ("suggested", False),
    ]
    assert {"source.chapters_suggested", "source.chapters_accepted", "source.chapters_saved"} <= set(events)
    # Back to the transcript's chapters.
    reset = owner_api.client.delete(f"/api/v1/sources/{aid}/chapters", headers=owner_api.headers()).json()
    assert reset["chapters_origin"] == "transcript" and len(reset["chapters"]) == 3
    # A new suggestion, dismissed.
    conn.post(path, {"chapters": [{"start": 0, "title": "One"}, {"start": 400, "title": "Two"}]})
    assert (
        owner_api.client.delete(f"/api/v1/sources/{aid}/chapters/suggestion", headers=owner_api.headers()).json()[
            "suggested"
        ]
        is None
    )
    # Two starts inside the same second are not two chapters.
    bad = owner_api.put(f"/sources/{aid}/chapters", {"chapters": [{"start": 0, "title": "A"}, {"start": 0.4}]})
    assert bad.status_code == 422 and bad.json()["code"] == "too_few_chapters"


def test_chapters_need_a_timed_transcript(owner_api: Api, conn: Any) -> None:
    cid = course(owner_api)
    audio = upload(owner_api, cid, "lecture.mp3", MP3 + b"no transcript")
    chapters = {"chapters": [{"start": 0, "title": "A"}, {"start": 60, "title": "B"}]}
    r = conn.post(f"/sources/{audio['id']}/chapters/suggestion", chapters)
    assert r.status_code == 409 and r.json()["code"] == "no_transcript"
    plain = upload(owner_api, cid, "notes.txt", b"First paragraph.\n\nSecond paragraph.\n")
    owner_api.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": plain["id"]})
    r = conn.post(f"/sources/{audio['id']}/chapters/suggestion", chapters)
    assert r.status_code == 409 and r.json()["code"] == "transcript_not_timed"
    # The learner can still add chapters by hand.
    mine = owner_api.put(f"/sources/{audio['id']}/chapters", chapters)
    assert mine.status_code == 200 and mine.json()["chapters_origin"] == "yours"


def test_furthest_point_heard_and_the_transcripts_concepts(owner_api: Api, conn: Any) -> None:
    cid, aid, tid = _audio_with_transcript(owner_api)
    owner_api.put(f"/sources/{aid}/playback", {"position_seconds": 400, "speed": 1})
    owner_api.put(f"/sources/{aid}/playback", {"position_seconds": 20, "speed": 1})
    play = owner_api.get(f"/sources/{aid}/playback").json()
    assert (play["position_seconds"], play["furthest_seconds"]) == (20, 400)
    sections = conn.get(f"/sources/{tid}").json()["sections"]
    assert len(sections) == 3
    created = conn.post(
        f"/courses/{cid}/concepts",
        {
            "concepts": [
                {"term": "Third normal form", "source_section_ids": [sections[1]["id"]]},
                {"term": "Candidate key", "source_section_ids": [sections[0]["id"]]},
                {"term": "Unrelated"},
            ]
        },
    )
    assert created.status_code == 201, created.json()
    concepts = owner_api.get(f"/sources/{aid}/transcript").json()["concepts"]
    assert [(c["term"], c["start"], c["end"]) for c in concepts] == [
        ("Candidate key", 0.0, 300.0),
        ("Third normal form", 300.0, 600.0),
    ]
