"""Optional: the waveform of an audio file, drawn by the web player as the bar you drag (2026-12-01).

When ffmpeg is installed (on PATH, or set with RS_AUDIO_TOOL_PATH; the -full Docker image has it), the worker
decodes the file once to 4 kHz mono, keeps the loudest sample of every slice and stores 400 heights (0-100) and the
exact length under storage_dir/renders by content hash. Without ffmpeg the player shows an even bar that works the
same way. Nothing is transcribed and nothing leaves the server.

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

WAVEFORM_VERSION = "w1"
BARS = 400
RATE = 4000  # samples a second: enough for loudness, cheap to decode
SLICE = 250  # samples per slice (1/16 s)
MAX_SECONDS = 86_400
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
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
    env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR", "LANG") if name in os.environ}
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        cmd,
        env=env,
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
    try:
        slices = decode_slices(ffmpeg, original, mime, get_settings().audio_waveform_timeout_seconds)
        result: dict[str, Any] = {
            "peaks": peaks_from_slices(slices),
            "duration": round(len(slices) * SLICE / RATE, 2),
        }
    except (WaveformFailure, OSError) as exc:
        result = {"error": exc.code if isinstance(exc, WaveformFailure) else "audio_unreadable"}
    _write(sha256, result)
    return result


def view(sha256: str) -> dict[str, Any]:
    """What the player can draw: ``ready`` with peaks, ``preparing`` while the worker decodes, or ``unavailable``
    (no ffmpeg on this server, or the file could not be decoded): then the bar is even."""
    data = read(sha256)
    if data.get("peaks"):
        return {"state": "ready", "peaks": data["peaks"], "duration": data.get("duration")}
    if data.get("error") or not available():
        return {"state": "unavailable", "peaks": [], "duration": None}
    return {"state": "preparing", "peaks": [], "duration": None}
