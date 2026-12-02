"""Optional: the waveform and chapters of an audio file, drawn by the web player as the bar you drag (2026-12-01).

When ffmpeg is installed (on PATH, or set with RS_AUDIO_TOOL_PATH; the -full Docker image has it), the worker
decodes the file once to 4 kHz mono, keeps the loudest sample of every slice and stores 400 heights (0-100) and the
exact length under storage_dir/renders by content hash. Chapters stored in the file (MP4/M4A chapters, ID3 CHAP in
MP3, Ogg/FLAC/Matroska chapters) are read with the same guards and kept with them; their titles are the file's own
text, shown as plain text. Without ffmpeg the player shows an even bar without chapters that works the same way.
Nothing is transcribed and nothing leaves the server.

Guards: ffmpeg reads the stored file with only the ``file`` protocol allowed (no network, no other files named
inside the audio), the demuxer is fixed by the type the upload was checked as, the environment is minimal and a
wall-clock timeout kills the whole process tree. RS_AUDIO_TOOL=off disables it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from array import array
from pathlib import Path
from typing import Any

from ..config import get_settings
from .renderer import _kill_tree

WAVEFORM_VERSION = "w2"  # w2: with the file's chapters
BARS = 400
RATE = 4000  # samples a second: enough for loudness, cheap to decode
SLICE = 250  # samples per slice (1/16 s)
MAX_SECONDS = 86_400
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
MAX_CHAPTERS = 200
MAX_CHAPTER_TITLE = 120
MAX_METADATA_BYTES = 512 * 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
DEMUXERS = {
    "audio/mpeg": "mp3",
    "audio/mp4": "mov",
    "audio/wav": "wav",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/webm": "matroska",
}
_CANDIDATES = (
    "/usr/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "/opt/homebrew/bin/ffmpeg",
    r"C:\ffmpeg\bin\ffmpeg.exe",
)


def find_ffmpeg() -> str | None:
    settings = get_settings()
    if settings.audio_tool == "off":
        return None
    if settings.audio_tool_path is not None:
        return str(settings.audio_tool_path) if settings.audio_tool_path.is_file() else None
    if found := shutil.which("ffmpeg"):
        return found
    return next((c for c in _CANDIDATES if Path(c).is_file()), None)


def available() -> bool:
    return find_ffmpeg() is not None


def cache_path(sha256: str) -> Path:
    if not _HEX64.match(sha256):
        raise ValueError("invalid digest")
    return get_settings().storage_dir / "renders" / sha256[:2] / f"{sha256}.wave-{WAVEFORM_VERSION}.json"


def read(sha256: str) -> dict[str, Any]:
    try:
        data = json.loads(cache_path(sha256).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(sha256: str, data: dict[str, Any]) -> None:
    path = cache_path(sha256)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.partial")
    partial.write_text(json.dumps(data), encoding="utf-8")
    os.replace(partial, path)


def peaks_from_slices(slices: list[int], bars: int = BARS) -> list[int]:
    """``bars`` heights 0-100 from per-slice peak amplitudes: the loudest slice in each bar, scaled to the file's
    loud parts (98th percentile, so one click does not flatten the rest) with a square root, which reads like
    loudness."""
    if not slices:
        return []
    n = len(slices)
    out = [max(slices[(i * n) // bars : max((i * n) // bars + 1, ((i + 1) * n) // bars)]) for i in range(bars)]
    ranked = sorted(out)
    top = ranked[min(len(ranked) - 1, int(len(ranked) * 0.98))] or max(ranked) or 1
    return [min(100, round(100 * (min(v, top) / top) ** 0.5)) for v in out]


def decode_slices(ffmpeg: str, original: Path, mime: str, timeout: int) -> list[int]:
    """Peak amplitude of every 1/16 s of the first audio stream. Raises WaveformFailure."""
    demuxer = DEMUXERS.get(mime)
    if demuxer is None:
        raise WaveformFailure("unsupported_audio")
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        demuxer,
        "-i",
        str(original),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(RATE),
        "-t",
        str(MAX_SECONDS),
        "-f",
        "s16le",
        "pipe:1",
    ]
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        cmd,
        env=_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name != "nt",
    )
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout
    timer = threading.Timer(timeout, lambda: _kill_tree(proc))
    timer.start()
    slices: list[int] = []
    rest = b""
    try:
        while chunk := proc.stdout.read(SLICE * 2 * 64):
            data = rest + chunk
            usable = len(data) - len(data) % (SLICE * 2)
            rest = data[usable:]
            samples = array("h")
            samples.frombytes(data[:usable])
            for i in range(0, len(samples), SLICE):
                part = samples[i : i + SLICE]
                slices.append(max(max(part), -min(part)))
        proc.wait(timeout=10)
    finally:
        timer.cancel()
    if time.monotonic() >= deadline:
        raise WaveformFailure("waveform_timeout")
    if proc.returncode != 0 and not slices:
        raise WaveformFailure("audio_unreadable")
    if not slices:
        raise WaveformFailure("no_audio")
    return slices


def _env() -> dict[str, str]:
    return {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR", "LANG") if name in os.environ}


def _unescape_pair(line: str) -> tuple[str, str] | None:
    """``key=value`` of an ffmetadata line, where ``\\`` escapes ``=``, ``;``, ``#``, ``\\`` and a newline."""
    key: list[str] = []
    value: list[str] = []
    target = key
    escaped = False
    for ch in line:
        if escaped:
            target.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "=" and target is key:
            target = value
        else:
            target.append(ch)
    return ("".join(key), "".join(value)) if target is value else None


def parse_chapters(text: str, duration: float | None = None) -> list[dict[str, Any]]:
    """The chapters in ffmpeg's ffmetadata output: ``[{start, end, title}]`` in seconds, sorted, inside the
    recording, at most MAX_CHAPTERS. One chapter covering everything is no chapter at all, so fewer than two gives
    ``[]``."""
    raw: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in text.splitlines():
        if line.startswith("["):
            current = {} if line.strip() == "[CHAPTER]" else None
            if current is not None:
                raw.append(current)
            continue
        if current is None or line.startswith((";", "#")):
            continue
        pair = _unescape_pair(line)
        if pair is not None:
            current[pair[0].strip().lower()] = pair[1]
    limit = duration if duration and duration > 0 else MAX_SECONDS
    chapters: list[dict[str, Any]] = []
    for item in raw[: MAX_CHAPTERS * 2]:
        try:
            num, den = (int(x) for x in item.get("timebase", "1/1000").split("/", 1))
            start = int(item["start"]) * num / den
            end = int(item["end"]) * num / den
        except (KeyError, ValueError, ZeroDivisionError):
            continue
        start, end = max(0.0, start), min(float(limit), end)
        if end - start < 1:
            continue
        title = clean_title(item.get("title", ""))
        chapters.append({"start": round(start, 2), "end": round(end, 2), "title": title})
    chapters.sort(key=lambda c: c["start"])
    chapters = chapters[:MAX_CHAPTERS]
    for n, chapter in enumerate(chapters, 1):
        chapter["title"] = chapter["title"] or f"Chapter {n}"
    return chapters if len(chapters) >= 2 else []


def clean_title(title: str) -> str:
    """A chapter title as plain text: no control characters, spaces collapsed, at most MAX_CHAPTER_TITLE."""
    return " ".join(_CONTROL.sub(" ", title or "").split())[:MAX_CHAPTER_TITLE].strip()


def chapters_from_starts(items: list[tuple[float, str]], duration: float | None) -> list[dict[str, Any]]:
    """``[{start, end, title}]`` from chapter starts and titles (from a transcript, the learner or an assistant):
    each chapter ends where the next one starts, the last at the end of the recording. The same rules as the file's
    chapters: inside the recording, at most MAX_CHAPTERS, under a second dropped, fewer than two is none."""
    limit = float(duration) if duration and duration > 0 else None
    starts: list[tuple[float, str]] = []
    for start, title in sorted(items, key=lambda x: x[0]):
        start = round(max(0.0, float(start)), 2)
        if limit is not None and start >= limit:
            continue
        if starts and start - starts[-1][0] < 1:
            continue
        starts.append((start, clean_title(title)))
    starts = starts[:MAX_CHAPTERS]
    chapters: list[dict[str, Any]] = []
    for i, (start, title) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else (limit if limit is not None else start + 1)
        chapters.append({"start": start, "end": round(end, 2), "title": title})
    chapters = [c for c in chapters if c["end"] - c["start"] >= 1]
    for n, chapter in enumerate(chapters, 1):
        chapter["title"] = chapter["title"] or f"Chapter {n}"
    return chapters if len(chapters) >= 2 else []


def read_chapters(
    ffmpeg: str, original: Path, mime: str, timeout: int, duration: float | None = None
) -> list[dict[str, Any]]:
    """The chapters stored in the file, or ``[]``. Copies no audio (``-c copy`` into ffmetadata), so it is quick."""
    demuxer = DEMUXERS.get(mime)
    if demuxer is None:
        return []
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        demuxer,
        "-i",
        str(original),
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-f",
        "ffmetadata",
        "pipe:1",
    ]
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd,
            env=_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=min(timeout, 60),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    return parse_chapters(done.stdout[:MAX_METADATA_BYTES].decode("utf-8", "replace"), duration)


class WaveformFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def prepare(sha256: str, original: Path, mime: str) -> dict[str, Any]:
    """Worker: the waveform and exact length of an audio file, made once per content hash. Never raises; a failure
    is kept so the player falls back to an even bar."""
    done = read(sha256)
    if done.get("peaks") or done.get("error"):
        return done
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        return {}
    timeout = get_settings().audio_waveform_timeout_seconds
    try:
        slices = decode_slices(ffmpeg, original, mime, timeout)
        duration = round(len(slices) * SLICE / RATE, 2)
        result: dict[str, Any] = {
            "peaks": peaks_from_slices(slices),
            "duration": duration,
            "chapters": read_chapters(ffmpeg, original, mime, timeout, duration),
        }
    except (WaveformFailure, OSError) as exc:
        result = {"error": exc.code if isinstance(exc, WaveformFailure) else "audio_unreadable"}
    _write(sha256, result)
    return result


def view(sha256: str) -> dict[str, Any]:
    """What the player can draw: ``ready`` with peaks and the file's chapters, ``preparing`` while the worker decodes,
    or ``unavailable`` (no ffmpeg on this server, or the file could not be decoded): then the bar is even and there are
    no chapters."""
    data = read(sha256)
    if data.get("peaks"):
        chapters = data.get("chapters") if isinstance(data.get("chapters"), list) else []
        return {"state": "ready", "peaks": data["peaks"], "duration": data.get("duration"), "chapters": chapters}
    if data.get("error") or not available():
        return {"state": "unavailable", "peaks": [], "duration": None, "chapters": []}
    return {"state": "preparing", "peaks": [], "duration": None, "chapters": []}
