"""Test 5 of the capacity plan: how many hours of audio per hour the test instance's transcriber manages, and how
long the last file waits (tools/loadtest/README.md).

    python transcribe.py --audio <folder of public-domain recordings> [--account 1]

Signs in as one synthetic learner of the TEST instance (127.0.0.1 only), uploads every audio file in the folder,
starts a transcription for each at once, then polls until all are done. Writes transcription.csv (per file: size,
length when RecallSpring reports it, seconds from start to done) and prints the speed factor.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import requests

AUDIO = {".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".webm"}
DONE = {"done", "completed", "ready", "failed", "stopped", "error"}


def state_of(view: dict[str, Any]) -> str:
    t = view.get("transcription") if isinstance(view.get("transcription"), dict) else view
    return str((t or {}).get("state") or (t or {}).get("status") or "")


def length_of(view: dict[str, Any]) -> float | None:
    t = view.get("transcription") if isinstance(view.get("transcription"), dict) else view
    for key in ("duration_seconds", "audio_seconds", "seconds", "duration"):
        if isinstance((t or {}).get(key), (int, float)):
            return float(t[key])
    return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--audio", required=True, type=Path)
    p.add_argument("--account", type=int, default=1, help="which synthetic learner (1 = the first)")
    p.add_argument("--out", type=Path, default=Path(os.environ.get("LOADTEST_OUT", ".")))
    p.add_argument(
        "--wait",
        type=float,
        default=0,
        help="seconds to wait before uploading (several runs at once test the fair turns between learners)",
    )
    args = p.parse_args(argv)
    api = os.environ.get("LOADTEST_API", "http://127.0.0.1:4418")
    if not api.startswith("http://127.0.0.1:"):
        sys.exit(f"refused: {api} is not on 127.0.0.1")
    accounts = json.loads(Path(os.environ["LOADTEST_ACCOUNTS"]).read_text(encoding="utf-8"))
    acc = accounts[args.account - 1]
    files = sorted(f for f in args.audio.iterdir() if f.suffix.lower() in AUDIO)
    if not files:
        sys.exit(f"no audio files in {args.audio}")

    time.sleep(args.wait)
    s = requests.Session()
    if (
        s.post(
            f"{api}/api/v1/auth/login",
            json={"username": acc["username"], "password": acc["password"]},
            timeout=30,
        ).status_code
        != 200
    ):
        sys.exit("sign-in failed")

    def headers() -> dict[str, str]:
        return {
            "X-CSRF-Token": s.cookies.get("rs_csrf") or "",
            "Idempotency-Key": str(uuid.uuid4()),
        }

    def call(method: str, url: str, **kw: Any) -> requests.Response:
        # The server closes an idle kept-alive connection after a few seconds; a request sent just then gets no
        # answer. Send it again on a new connection (the same Idempotency-Key, so a write is never done twice).
        for attempt in range(3):
            try:
                return s.request(method, url, **kw)
            except requests.ConnectionError:
                if attempt == 2:
                    raise
                time.sleep(1)
        raise AssertionError("unreachable")

    jobs = []
    for f in files:
        with f.open("rb") as fh:
            r = call(
                "POST",
                f"{api}/api/v1/sources",
                files={"file": (f.name, fh)},
                data={"course_id": acc["course_id"]},
                headers=headers(),
                timeout=600,
            )
        r.raise_for_status()
        jobs.append({"file": f.name, "bytes": f.stat().st_size, "source": r.json()["id"]})
        print(f"uploaded {f.name}", flush=True)
    started = time.monotonic()
    for j in jobs:
        # The worker first reads the recording's length; until then starting is refused, so try again for 5 min.
        for _ in range(60):
            r = call(
                "POST",
                f"{api}/api/v1/sources/{j['source']}/transcription",
                json={},
                headers=headers(),
                timeout=60,
            )
            if r.status_code < 400 or r.status_code >= 500:
                break
            time.sleep(5)
        r.raise_for_status()
        j["started"] = time.monotonic()
    pending = list(jobs)
    while pending:
        time.sleep(10)
        for j in list(pending):
            view = call("GET", f"{api}/api/v1/sources/{j['source']}/transcription", timeout=30).json()
            state = state_of(view)
            if state in DONE:
                j["state"], j["seconds"], j["audio_seconds"] = (
                    state,
                    time.monotonic() - j["started"],
                    length_of(view),
                )
                pending.remove(j)
                print(f"{j['file']}: {state} after {j['seconds']:.0f} s", flush=True)
    wall = time.monotonic() - started
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "transcription.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(
            fh,
            fieldnames=["file", "bytes", "audio_seconds", "state", "seconds"],
            extrasaction="ignore",
        )
        w.writeheader()
        w.writerows(jobs)
    audio = sum(j["audio_seconds"] or 0 for j in jobs)
    print(
        f"{len(jobs)} files in {wall:.0f} s"
        + (
            f"; {audio / 3600:.2f} h of audio, {audio / wall:.1f}x real time"
            if audio
            else "; lengths not reported, see transcription.csv"
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
