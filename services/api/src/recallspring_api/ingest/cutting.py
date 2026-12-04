"""Cutting a recording into pieces for the transcriber (2026-12-04).

ffmpeg finds the quiet stretches (``silencedetect``); a piece ends in the middle of the quiet stretch nearest to
about three minutes, never before two or after five (no silence there: a plain cut at three minutes). Each piece
gets a little audio from both neighbours so no word is cut in half; when the pieces are joined, only the text from
its own part (``keep_from`` to ``keep_to``) is kept. Each piece is stored as 16 kHz mono FLAC, what Whisper reads.

The same guards as the waveform (waveform.py): only the ``file`` protocol, the demuxer fixed by the checked type, a
minimal environment and a wall-clock timeout for the whole process tree. Nothing here leaves the server.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path

from .renderer import _kill_tree
from .waveform import DEMUXERS, MAX_SECONDS, _env

TARGET = 180.0
SHORTEST = 120.0
LONGEST = 300.0
OVERLAP = 1.5
NOISE = "-35dB"
QUIET = 0.4  # seconds of quiet that count as a pause

_SILENCE = re.compile(r"silence_(start|end):\s*(-?\d+(?:\.\d+)?)")
_DURATION = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
_TIME = re.compile(r"time=(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


class CutFailure(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        cmd,
        env=_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
    )
    timer = threading.Timer(timeout, lambda: _kill_tree(proc))
    timer.start()
    try:
        assert proc.stderr is not None
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.wait(timeout=10)
    finally:
        timer.cancel()
    return proc.returncode, err


def _input(ffmpeg: str, original: Path, mime: str) -> list[str]:
    demuxer = DEMUXERS.get(mime)
    if demuxer is None:
        raise CutFailure("unsupported_audio")
    return [ffmpeg, "-nostdin", "-hide_banner", "-protocol_whitelist", "file", "-f", demuxer]


def _seconds(match: re.Match[str]) -> float:
    h, m, s = match.groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_silences(log: str) -> tuple[list[tuple[float, float]], float | None]:
    """The quiet stretches ``[(start, end)]`` and the length in silencedetect's log (an open stretch at the end
    lasts to the end)."""
    silences: list[tuple[float, float]] = []
    start: float | None = None
    for kind, value in _SILENCE.findall(log):
        if kind == "start":
            start = max(0.0, float(value))
        elif start is not None:
            silences.append((start, float(value)))
            start = None
    times = [_seconds(m) for m in _TIME.finditer(log)]
    duration_match = _DURATION.search(log)
    duration = times[-1] if times else (_seconds(duration_match) if duration_match else None)
    if start is not None and duration is not None and duration > start:
        silences.append((start, duration))
    return silences, duration


def silences(ffmpeg: str, original: Path, mime: str, timeout: int) -> tuple[list[tuple[float, float]], float]:
    cmd = [
        *_input(ffmpeg, original, mime),
        "-loglevel",
        "info",
        "-i",
        str(original),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-t",
        str(MAX_SECONDS),
        "-af",
        f"silencedetect=n={NOISE}:d={QUIET}",
        "-f",
        "null",
        "-",
    ]
    code, log = _run(cmd, timeout)
    found, duration = parse_silences(log)
    if code != 0 or not duration or duration <= 0:
        raise CutFailure("audio_unreadable")
    return found, min(duration, float(MAX_SECONDS))


def plan_cuts(
    duration: float,
    quiet: list[tuple[float, float]],
    target: float = TARGET,
    shortest: float = SHORTEST,
    longest: float = LONGEST,
) -> list[float]:
    """Where pieces end, without the end of the recording: the middle of the quiet stretch nearest to ``target``
    after the last cut, between ``shortest`` and ``longest``; a plain cut at ``target`` when there is none. A last
    piece shorter than ``shortest`` joins the one before when that stays within ``longest``."""
    middles = sorted((a + b) / 2 for a, b in quiet if b > a)
    cuts: list[float] = []
    last = 0.0
    while duration - last > longest:
        options = [m for m in middles if shortest <= m - last <= longest]
        cut = min(options, key=lambda m: abs(m - last - target)) if options else last + target
        cuts.append(round(cut, 3))
        last = cut
    if cuts and duration - cuts[-1] < shortest and duration - (cuts[-2] if len(cuts) > 1 else 0.0) <= longest:
        cuts.pop()
    return cuts


def pieces(duration: float, cuts: list[float], overlap: float = OVERLAP) -> list[tuple[float, float, float, float]]:
    """``(start, end, keep_from, keep_to)`` for each piece: its own part plus ``overlap`` seconds on each side."""
    edges = [0.0, *cuts, duration]
    out = []
    for a, b in zip(edges, edges[1:], strict=False):
        out.append((round(max(0.0, a - overlap), 3), round(min(duration, b + overlap), 3), a, b))
    return out


def cut(ffmpeg: str, original: Path, mime: str, start: float, end: float, out: Path, timeout: int) -> None:
    """One piece as 16 kHz mono FLAC. Raises CutFailure."""
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_name(f".{out.name}.{os.getpid()}.partial.flac")
    cmd = [
        *_input(ffmpeg, original, mime),
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{end - start:.3f}",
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
        "16000",
        "-c:a",
        "flac",
        "-y",
        str(partial),
    ]
    code, _ = _run(cmd, timeout)
    if code != 0 or not partial.is_file() or partial.stat().st_size == 0:
        partial.unlink(missing_ok=True)
        raise CutFailure("audio_unreadable")
    os.replace(partial, out)
