"""Uploaded decks and exports are read in a separate process (2026-12-06).

Anki decks and ChatGPT exports are untrusted files, like PDFs: a deck can unpack to a SQLite file of any shape and an
export can hold a huge ``conversations.json``. They are read in a ``python -I`` process with a timeout and, where the
OS allows it, a memory limit (``extract._limit_memory``), so a hostile file fails its own import instead of taking
the API down for everyone. The preview still comes back in the same request.

Run directly:  python -I -m recallspring_api.ingest.isolated <task> <args.json> <out.json>
The child writes ``{"ok": ...}`` or ``{"error": {"status", "code", "message"}}`` to ``out.json``; any other ending
(a crash, the memory limit, the timeout) is reported as a short error code.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from ..config import get_settings
from ..errors import ApiError


def _anki(args: dict[str, Any]) -> dict[str, Any]:
    from ..services.anki_import import parse_deck

    return parse_deck(Path(args["path"]), args["filename"], args["max_plan_bytes"])


def _chatgpt(args: dict[str, Any]) -> dict[str, Any]:
    from ..services.chatgpt_import import scan_export

    return scan_export(Path(args["root"]), args["timezone"], args["max_json_bytes"], args["max_text_bytes"])


TASKS = {"anki": _anki, "chatgpt": _chatgpt}


def _call(task: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run the task here; its own refusals come back as an error entry."""
    from . import anki

    try:
        return {"ok": TASKS[task](args)}
    except anki.AnkiError as exc:
        status = 413 if exc.code == "deck_too_large" else 422
        return {"error": {"status": status, "code": exc.code, "message": exc.message}}
    except ApiError as exc:
        return {"error": {"status": exc.status, "code": exc.code, "message": exc.message}}


def _result(data: dict[str, Any]) -> dict[str, Any]:
    if "error" in data:
        e = data["error"]
        raise ApiError(int(e["status"]), str(e["code"]), str(e["message"]))
    return data["ok"]


def run(task: str, args: dict[str, Any]) -> dict[str, Any]:
    """Called by the API: read the file in a separate process; raise its refusal as an ``ApiError``."""
    settings = get_settings()
    if settings.extraction_isolation == "inprocess":
        return _result(_call(task, args))
    tmp = settings.storage_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    stem = tmp / f"isolated-{uuid.uuid4().hex}"
    args_file, out_file = stem.with_suffix(".args.json"), stem.with_suffix(".out.json")
    args_file.write_text(json.dumps(args), encoding="utf-8")
    cmd = [
        sys.executable,
        "-I",
        "-m",
        "recallspring_api.ingest.isolated",
        task,
        str(args_file),
        str(out_file),
        str(tmp),
    ]
    try:
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                cmd, capture_output=True, timeout=settings.import_timeout_seconds, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise ApiError(422, "import_timeout", "Reading this file took too long; it was stopped.") from exc
        if proc.returncode != 0 or not out_file.exists():
            raise ApiError(422, "import_unreadable", "This file could not be read.")
        try:
            data = json.loads(out_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ApiError(422, "import_unreadable", "This file could not be read.") from exc
        return _result(data)
    finally:
        args_file.unlink(missing_ok=True)
        out_file.unlink(missing_ok=True)


def main(argv: list[str]) -> int:
    from .extract import _limit_memory

    _limit_memory()
    task, args_file, out_file, tmp = argv[1], Path(argv[2]), Path(argv[3]), argv[4]
    tempfile.tempdir = tmp  # only this process: unpacked decks go next to the stored files, not to /tmp
    data = _call(task, json.loads(args_file.read_text(encoding="utf-8")))
    out_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
