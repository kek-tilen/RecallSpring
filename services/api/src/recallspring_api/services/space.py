"""One space allowance per learner (ADR-016 §3, 2026-12-07).

Everything a learner's files take counts: the library (originals), files in Recently deleted until they are removed,
staged imports (ChatGPT exports, Anki decks), exports waiting to be downloaded, and what is made from their files
(rendered pages, waveforms, transcription pieces). Identical files of one learner are stored once and count once;
archived files are still on the disk and still count.

The allowance is ``RS_LEARNER_STORAGE_BYTES``; unset, a Cloud server gives 200 MB and a self-hosted install the
2 GiB library limit it always had (``RS_MAX_LIBRARY_BYTES``). Over the allowance only new uploads, imports and
transcriptions are refused, with what to delete; nothing already saved is touched and studying goes on.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..errors import ApiError
from ..ingest.storage import render_key
from ..models import Source, Transcription, User

CLOUD_DEFAULT = 200 * 1024**2


def allowance() -> int:
    s = get_settings()
    if s.learner_storage_bytes is not None:
        return s.learner_storage_bytes
    return CLOUD_DEFAULT if s.deployment == "cloud" else s.max_library_bytes


def _folder_bytes(path: Path) -> int:
    try:
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    except OSError:
        return 0


def _originals(db: Session, user_id: uuid.UUID) -> tuple[int, int]:
    """(library, recently deleted): each stored file once, in the library when any live row keeps it."""
    rows = db.execute(
        select(Source.storage_key, func.max(Source.byte_size), func.bool_or(Source.deleted_at.is_(None)))
        .where(Source.user_id == user_id)
        .group_by(Source.storage_key)
    ).all()
    library = sum(int(size or 0) for _, size, live in rows if live)
    deleted = sum(int(size or 0) for _, size, live in rows if not live)
    return library, deleted


def _derived(db: Session, user_id: uuid.UUID) -> int:
    root = get_settings().storage_dir
    total = 0
    for sha in db.scalars(select(Source.sha256).where(Source.user_id == user_id).distinct()):
        name = render_key(user_id, sha)
        for path in (root / "renders" / name[:2]).glob(f"{name}.*"):
            total += _folder_bytes(path) if path.is_dir() else path.stat().st_size if path.exists() else 0
    for tid in db.scalars(select(Transcription.id).where(Transcription.user_id == user_id)):
        total += _folder_bytes(root / "transcription" / str(tid))
    return total


def usage(db: Session, user: User) -> dict[str, Any]:
    root = get_settings().storage_dir
    library, deleted = _originals(db, user.id)
    kinds = {
        "library": library,
        "deleted": deleted,
        "imports": _folder_bytes(root / "imports" / str(user.id)) + _folder_bytes(root / "anki" / str(user.id)),
        "exports": _folder_bytes(root / "exports" / str(user.id)),
        "derived": _derived(db, user.id),
    }
    used = sum(kinds.values())
    return {"allowance_bytes": allowance(), "used_bytes": used, "kinds": kinds}


def megabytes(n: int) -> str:
    return f"{n / 1024**2:.0f} MB" if n < 1024**3 else f"{n / 1024**3:.1f} GB".replace(".0 GB", " GB")


SPACE_LOCK = 727_170_004  # pg advisory lock class, with the learner as second key: one space check at a time each


def _wait_for_turn(db: Session, user_id: uuid.UUID) -> None:
    """Hold the learner's space lock until the caller's transaction ends (2026-12-17): two uploads at
    once each saw room for itself and together went over the allowance. Other learners are not held up; another
    learner sharing the 32-bit slot only waits a moment."""
    slot = int.from_bytes(user_id.bytes[:4], "big", signed=True)
    db.execute(select(func.pg_advisory_xact_lock(SPACE_LOCK, slot)))


def check(db: Session, user: User, size: int, what: str) -> None:
    """Refuse ``what`` (e.g. "Lecture 8.mp3 (58 MB)") when it does not fit the learner's allowance (413). Checks of
    one learner wait for each other until the transaction that saves the file ends."""
    _wait_for_turn(db, user.id)
    u = usage(db, user)
    left = u["allowance_bytes"] - u["used_bytes"]
    if size <= left:
        return
    deleted = u["kinds"]["deleted"]
    hint = (
        f"Delete something in Recently deleted ({megabytes(deleted)}) or files you no longer need, then try again."
        if deleted
        else "Delete files you no longer need (archived files still count), then try again."
    )
    raise ApiError(
        413,
        "space_full",
        f"{what} does not fit: you have {megabytes(max(left, 0))} of your {megabytes(u['allowance_bytes'])} left. "
        f"{hint} Studying, reviews and grading go on as usual.",
        {"allowance_bytes": u["allowance_bytes"], "used_bytes": u["used_bytes"], "needed_bytes": size},
    )
