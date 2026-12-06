"""Transcription by the server's own transcriber (2026-12-04): cutting at silence, fair turns, nodes that lease
pieces over HTTPS, daily limits, and the joined timed transcript linked to the recording."""

from __future__ import annotations

import io
import math
import uuid
import wave
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.ingest import cutting, waveform
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app
from recallspring_api.models import TranscriptionPiece
from recallspring_api.services import transcription as svc

from .conftest import Api, FrozenClock, make_user

# ---------------------------------------------------------------- pure parts


def test_cuts_fall_in_the_middle_of_the_pause_nearest_three_minutes() -> None:
    quiet = [(100.0, 101.0), (170.0, 171.0), (200.0, 202.0), (390.0, 392.0), (600.0, 601.0)]
    assert cutting.plan_cuts(700.0, quiet) == [170.5, 391.0, 600.5]
    # No pause between two and five minutes: a plain cut at three.
    assert cutting.plan_cuts(400.0, []) == [180.0]
    # Up to five minutes is one piece.
    assert cutting.plan_cuts(290.0, []) == []
    assert cutting.plan_cuts(310.0, [(170.0, 171.0)]) == [170.5]
    pieces = cutting.pieces(400.0, [180.0])
    assert pieces == [(0.0, 181.5, 0.0, 180.0), (178.5, 400.0, 180.0, 400.0)]


def test_silencedetect_log_is_read() -> None:
    log = (
        "  Duration: 00:00:12.00, start: 0.000000, bitrate: 128 kb/s\n"
        "[silencedetect @ 0x1] silence_start: 1.002\n[silencedetect @ 0x1] silence_end: 2.001 | silence_duration: 1\n"
        "[silencedetect @ 0x1] silence_start: 11.5\nsize=N/A time=00:00:12.00 bitrate=N/A speed= 500x\n"
    )
    assert cutting.parse_silences(log) == ([(1.002, 2.001), (11.5, 12.0)], 12.0)


def test_fair_turns_by_audio_seconds() -> None:
    t0 = datetime(2026, 12, 4, tzinfo=UTC)
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    rows = []
    ids: dict[uuid.UUID, str] = {}
    for user, label, n, created in (
        (a, "A", 5, t0),
        (b, "B", 2, t0 + timedelta(minutes=1)),
        (c, "C", 1, t0 + timedelta(minutes=2)),
    ):
        for seq in range(n):
            pid = uuid.uuid4()
            ids[pid] = f"{label}{seq}"
            rows.append((pid, user, created, seq, 180.0))
    order = [ids[p] for p in svc.fair_order(rows)]
    assert order == ["A0", "B0", "C0", "A1", "B1", "A2", "A3", "A4"]


def test_vtt_has_the_note_and_times() -> None:
    text = svc.to_vtt(
        [{"start": 0.0, "end": 2.5, "text": "Hello --> there"}, {"start": 3661.2, "end": 3662, "text": "x"}],
        "Made here.",
    )
    assert text.startswith("WEBVTT\n\nNOTE Made here.\n\n00:00:00.000 --> 00:00:02.500\nHello -> there\n")
    assert "01:01:01.200 --> 01:01:02.000" in text


# ---------------------------------------------------------------- with the API

needs_ffmpeg = pytest.mark.skipif(not waveform.available(), reason="ffmpeg is not installed")


def _talk_wav(seconds: int, rate: int = 8000) -> bytes:
    """A tone with a second of real silence every other second."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(seconds * rate):
            loud = 0.8 if (i // rate) % 2 == 0 else 0.0
            frames += int(32767 * loud * math.sin(2 * math.pi * 440 * i / rate)).to_bytes(2, "little", signed=True)
        w.writeframes(bytes(frames))
    return buf.getvalue()


@pytest.fixture
def short_pieces(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pieces of about 3 s (2-5 s) so a 12 s file makes several."""
    monkeypatch.setattr(cutting, "TARGET", 3.0)
    monkeypatch.setattr(cutting, "SHORTEST", 2.0)
    monkeypatch.setattr(cutting, "LONGEST", 5.0)
    monkeypatch.setattr(cutting, "OVERLAP", 0.25)


class Node:
    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}

    def post(self, path: str, json: Any) -> Any:
        return self.client.post(f"/api/v1{path}", json=json, headers=self.headers)

    def get(self, path: str) -> Any:
        return self.client.get(f"/api/v1{path}", headers=self.headers)

    def lease(self, batch: int = 1) -> list[dict[str, Any]]:
        r = self.post("/transcriber/lease", {"batch": batch, "model": "small", "device": "cpu", "speed": 2.0})
        assert r.status_code == 200, r.text
        return r.json()["pieces"]

    def answer(self, piece: dict[str, Any], text: str) -> Any:
        segs = [{"start": 0.0, "end": piece["seconds"], "text": text}]
        return self.post(
            f"/transcriber/pieces/{piece['id']}/result", {"segments": segs, "language": "en", "model": "small"}
        )


def _node(api: Api, name: str = "laptop") -> Node:
    r = api.post("/transcriber/nodes", {"name": name})
    assert r.status_code == 201, r.text
    assert r.json()["token"].startswith("rsn_") and r.headers["cache-control"] == "no-store"
    return Node(api.client, r.json()["token"])


def _recording(api: Api, seconds: int = 12) -> str:
    course = api.post("/courses", {"title": f"Lectures {uuid.uuid4().hex[:6]}"}).json()["id"]
    r = api.upload(course, "lecture.wav", _talk_wav(seconds))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_without_a_running_transcriber_nothing_is_queued(owner_api: Api) -> None:
    source = _recording(owner_api, 2)
    view = owner_api.get(f"/sources/{source}/transcription").json()
    assert view["available"] is False and view["transcription"] is None and view["minutes_left_today"] == 60
    r = owner_api.post(f"/sources/{source}/transcription", {})
    assert r.status_code == 409 and r.json()["code"] == "no_transcriber"


@needs_ffmpeg
def test_a_recording_is_cut_transcribed_by_a_node_and_linked_as_its_transcript(
    owner_api: Api, short_pieces: None
) -> None:
    node = _node(owner_api)
    assert node.lease() == []  # seen now: the feature is offered
    source = _recording(owner_api)
    assert owner_api.post(f"/sources/{source}/transcription", {"language": "xx-YYYYY"}).status_code == 422
    started = owner_api.post(f"/sources/{source}/transcription", {"language": "en"})
    assert started.status_code == 201 and started.json()["transcription"]["status"] == "preparing", started.text
    again = owner_api.post(f"/sources/{source}/transcription", {})
    assert again.status_code == 409 and again.json()["code"] == "already_transcribing"
    run_pending()
    view = owner_api.get(f"/sources/{source}/transcription").json()["transcription"]
    assert view["status"] == "queued" and view["pieces"] >= 3 and 11.5 < view["seconds"] <= 12.1, view

    first, second = node.lease(batch=2)
    audio = node.get(f"/transcriber/pieces/{first['id']}/audio")
    assert audio.status_code == 200 and audio.content[:4] == b"fLaC"
    assert node.post("/transcriber/heartbeat", {"piece_ids": [first["id"], str(uuid.uuid4())]}).json()["lost"] != []

    # The second piece is in first: its lines wait for the first.
    assert node.answer(second, "Second part.").json() == {"accepted": True}
    running = owner_api.get(f"/sources/{source}/transcription").json()["transcription"]
    assert running["status"] == "running" and running["lines"] == [] and running["pieces_done"] == 1
    node.answer(first, "First part.")
    lines = owner_api.get(f"/sources/{source}/transcription").json()["transcription"]["lines"]
    assert [line["text"] for line in lines] == ["First part.", "Second part."]

    while rest := node.lease(batch=4):
        for piece in rest:
            node.answer(piece, "More.")
    done = owner_api.get(f"/sources/{source}/transcription").json()["transcription"]
    assert done["status"] == "done" and done["models"] == ["small"] and done["transcript_source_id"], done
    recording = owner_api.get(f"/sources/{source}").json()
    assert recording["transcript_source_id"] == done["transcript_source_id"]
    transcript = owner_api.get(f"/sources/{source}/transcript").json()
    assert [c["text"] for c in transcript["cues"]][:2] == ["First part.", "Second part."]
    meta = owner_api.get(f"/sources/{done['transcript_source_id']}").json()
    assert meta["origin"] == "transcribed" and meta["filename"] == "lecture (transcript).vtt"
    assert not svc.piece_dir(uuid.UUID(done["id"])).exists()  # the cut audio is gone
    # A recording with a transcript is not transcribed again.
    assert owner_api.post(f"/sources/{source}/transcription", {}).json()["code"] == "has_transcript"


@needs_ffmpeg
def test_nodes_only_reach_their_own_pieces_and_learners_cannot_act_as_nodes(owner_api: Api, short_pieces: None) -> None:
    laptop, other = _node(owner_api), _node(owner_api, "spare")
    laptop.lease()
    source = _recording(owner_api)
    owner_api.post(f"/sources/{source}/transcription", {})
    run_pending()
    (piece,) = laptop.lease()
    assert other.get(f"/transcriber/pieces/{piece['id']}/audio").status_code == 404
    assert other.answer(piece, "Not mine.").json() == {"accepted": False}
    assert owner_api.post("/transcriber/lease", {"batch": 1}).status_code == 401  # a session is not a node
    assert Node(owner_api.client, "rsn_wrong").post("/transcriber/lease", {}).status_code == 401

    make_user("learner")
    with TestClient(create_app()) as c:
        learner = Api(c)
        learner.login("learner")
        assert learner.get("/transcriber/nodes").json()["code"] == "not_server_owner"
        assert learner.get(f"/sources/{source}/transcription").status_code == 404

    # Removing a node revokes its token at once and puts its pieces back in the queue.
    nodes = owner_api.get("/transcriber/nodes").json()["nodes"]
    laptop_id = next(n["id"] for n in nodes if n["name"] == "laptop")
    assert (
        owner_api.client.delete(f"/api/v1/transcriber/nodes/{laptop_id}", headers=owner_api.headers()).status_code
        == 200
    )
    assert laptop.post("/transcriber/lease", {}).status_code == 401
    assert piece["id"] in [p["id"] for p in other.lease(batch=16)]


@needs_ffmpeg
def test_a_lease_that_runs_out_goes_to_another_node(owner_api: Api, short_pieces: None, frozen: FrozenClock) -> None:
    a, b = _node(owner_api, "a"), _node(owner_api, "b")
    a.lease()
    source = _recording(owner_api)
    owner_api.post(f"/sources/{source}/transcription", {})
    run_pending()
    (piece,) = a.lease()
    frozen.advance(seconds=get_settings().transcription_lease_seconds + 1)
    taken = b.lease(batch=16)
    assert piece["id"] in [p["id"] for p in taken]
    assert a.answer(piece, "Too late.").json() == {"accepted": False}


@needs_ffmpeg
def test_stop_keeps_the_text_so_far(owner_api: Api, short_pieces: None) -> None:
    node = _node(owner_api)
    node.lease()
    source = _recording(owner_api)
    owner_api.post(f"/sources/{source}/transcription", {})
    run_pending()
    (piece,) = node.lease()
    node.answer(piece, "Only this.")
    tid = owner_api.get(f"/sources/{source}/transcription").json()["transcription"]["id"]
    stopped = owner_api.post(f"/transcriptions/{tid}/stop").json()["transcription"]
    assert stopped["status"] == "stopped" and stopped["pieces"] == 1 and stopped["transcript_source_id"]
    assert node.lease(batch=16) == []
    assert [c["text"] for c in owner_api.get(f"/sources/{source}/transcript").json()["cues"]] == ["Only this."]


def test_daily_minutes_push_the_rest_to_later_days(
    owner_api: Api, monkeypatch: pytest.MonkeyPatch, frozen: FrozenClock
) -> None:
    monkeypatch.setattr(get_settings(), "transcription_learner_daily_minutes", 10)
    with new_session() as db:
        from recallspring_api.models import User

        user = db.query(User).first()
        assert user is not None
        days = svc.allocate_days(db, user.id, [180.0] * 8)
    day0 = date(2026, 11, 19)
    assert days == [day0] * 3 + [day0 + timedelta(days=1)] * 3 + [day0 + timedelta(days=2)] * 2
    assert TranscriptionPiece.__tablename__ == "transcription_pieces"


def _course_of(api: Api, source: str) -> dict[str, Any]:
    course_id = api.get(f"/sources/{source}").json()["course_id"]
    return api.get(f"/courses/{course_id}").json()


@needs_ffmpeg
def test_deleting_the_course_ends_its_transcriptions_and_frees_the_minutes(owner_api: Api, short_pieces: None) -> None:
    """D10 (2026-12-06): pieces of a deleted recording were never leased, so the transcription stayed queued, its
    audio pieces stayed on disk and its minutes stayed booked."""
    node = _node(owner_api)
    node.lease()
    source = _recording(owner_api)
    owner_api.post(f"/sources/{source}/transcription", {})
    run_pending()
    tid = owner_api.get(f"/sources/{source}/transcription").json()["transcription"]["id"]
    assert svc.piece_dir(uuid.UUID(tid)).exists()
    booked = owner_api.get(f"/sources/{source}/transcription").json()["minutes_left_today"]
    course = _course_of(owner_api, source)
    r = owner_api.client.request(
        "DELETE",
        f"/api/v1/courses/{course['id']}",
        json={"confirm_title": course["title"]},
        headers=owner_api.headers(),
    )
    assert r.status_code == 200, r.text
    with new_session() as db:
        t = db.get(svc.Transcription, uuid.UUID(tid))
        assert t is not None and t.status == "stopped" and t.error == "recording_deleted"
        statuses = {p.status for p in db.query(TranscriptionPiece).filter_by(transcription_id=t.id)}
        assert statuses == {"dropped"}
        assert svc.minutes_left_today(db, db.get(svc.User, t.user_id)) >= booked
    assert not svc.piece_dir(uuid.UUID(tid)).exists()
    assert node.lease(batch=16) == []


@needs_ffmpeg
def test_the_worker_stops_transcriptions_whose_recording_is_gone(owner_api: Api, short_pieces: None) -> None:
    node = _node(owner_api)
    node.lease()
    source = _recording(owner_api)
    owner_api.post(f"/sources/{source}/transcription", {})
    run_pending()
    with new_session() as db:  # deleted some other way than deleting the course
        recording = db.get(svc.Source, uuid.UUID(source))
        assert recording is not None
        recording.deleted_at = datetime.now(UTC)
        db.commit()
    assert svc.stop_deleted_now() == 1
    assert svc.stop_deleted_now() == 0
    assert owner_api.get(f"/sources/{source}/transcription").status_code in (200, 404)
