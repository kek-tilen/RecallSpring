"""The learner's own AI key for grading in the app (2026-11-29, docs/04 → Grading in the app).

Each key is one file in ``secrets_dir``, encrypted with age to the server's identity:
``RS_SECRETS_KEY`` when set, otherwise ``server.agekey`` created once next to it (owner-only). The key is never in the
database (so never in backups), never in logs or audit, and never sent back to the browser: only its last four
characters are kept, in ``ai_grading_connections.key_hint``. After a restore on another server the learner adds it
again.

Files (2026-11-29, several connections): ``grading-<user id>-<connection id>.age`` for each connection, and
``grading-<user id>.age``, which stays the key of the default model's connection, so the previous version (one
connection) keeps working after a rollback. ``connection_id=None`` below means that file.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pyrage
from pyrage import x25519

from ..config import get_settings
from .siwc_store import _dir, _write_atomic

SERVER_KEY_FILE = "server.agekey"
MAX_KEY_CHARS = 400


def _identity() -> x25519.Identity:
    configured = get_settings().secrets_key
    if configured is not None:
        return x25519.Identity.from_str(configured.get_secret_value().strip())
    path = _dir() / SERVER_KEY_FILE
    try:
        return x25519.Identity.from_str(path.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        identity = x25519.Identity.generate()
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:  # another process created it first: use that one
            return x25519.Identity.from_str(path.read_text(encoding="utf-8").strip())
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(identity) + "\n")
        return identity


def _path(user_id: uuid.UUID, connection_id: uuid.UUID | None = None) -> Path:
    if connection_id is None:
        return _dir() / f"grading-{user_id}.age"
    return _dir() / f"grading-{user_id}-{connection_id}.age"


def hint(api_key: str) -> str:
    """What may be shown of a key: its last four characters."""
    return api_key.strip()[-4:]


def save(user_id: uuid.UUID, api_key: str, connection_id: uuid.UUID | None = None) -> None:
    identity = _identity()
    sealed = pyrage.encrypt(api_key.strip().encode("utf-8"), [identity.to_public()])
    _write_atomic(_path(user_id, connection_id), sealed)


def load(user_id: uuid.UUID, connection_id: uuid.UUID | None = None) -> str | None:
    """The key, or None when there is none or it cannot be opened (another server's identity: add it again)."""
    try:
        raw = _path(user_id, connection_id).read_bytes()
    except FileNotFoundError:
        return None
    try:
        return pyrage.decrypt(raw, [_identity()]).decode("utf-8")
    except (pyrage.DecryptError, pyrage.IdentityError, ValueError, OSError):
        return None


def delete(user_id: uuid.UUID, connection_id: uuid.UUID | None = None) -> None:
    _path(user_id, connection_id).unlink(missing_ok=True)


def delete_all(user_id: uuid.UUID) -> None:
    """Every grading key of this learner (Remove all keys)."""
    for path in _dir().glob(f"grading-{user_id}*.age"):
        path.unlink(missing_ok=True)
