"""The removed-for-good list (services/removed.py, 2026-12-08): every removal for good is listed with its reason,
outside the database, and whatever is on it is removed again when it shows up in the database (a restored backup)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from recallspring_api import backup, offsite
from recallspring_api.config import get_settings
from recallspring_api.db import new_session
from recallspring_api.models import Concept, Course, Source, User
from recallspring_api.services import purge, removed

from .conftest import Api, FrozenClock
from .test_purge import _confirm, _course, _delete_course, _learner, _upload


def _lines() -> list[dict[str, Any]]:
    path = get_settings().removed_list_file
    if not path.exists():
        return []
    return [
        row
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and "id" in (row := json.loads(line))
    ]


def test_each_way_of_removing_for_good_is_listed_with_its_reason(owner_api: Api, frozen: FrozenClock) -> None:
    on_purpose = _course(owner_api, "Chemistry")
    _delete_course(owner_api, on_purpose, "Chemistry")
    r = owner_api.post("/deleted/purge", {"confirm": "delete", "items": [{"type": "course", "id": on_purpose}]})
    assert r.status_code == 200, r.text

    kept = _course(owner_api)
    old = _upload(owner_api, kept, "old.md")
    owner_api.post("/sources/delete", {"source_ids": [old["id"]]})
    frozen.advance(days=31)
    purge.run_due()

    api, user = _learner()
    _confirm(api)
    assert api.post("/settings/account/delete", {"username": "marko"}).status_code == 204
    purge.run_due()

    seen = {(e["reason"], e["table"], e["id"]) for e in _lines()}
    assert ("delete_now", "courses", on_purpose) in seen
    assert ("expired", "sources", old["id"]) in seen
    assert ("account_deleted", "users", str(user.id)) in seen
    assert all(set(e) == {"at", "reason", "table", "id", "user_id"} for e in _lines())  # ids only, never content
    assert "Chemistry" not in get_settings().removed_list_file.read_text(encoding="utf-8")


def test_whatever_is_on_the_list_is_removed_again(owner_api: Api) -> None:
    """As after restoring a backup taken before the removal: the rows are back, the list removes them again, with
    everything that hangs on them. A row a learner's restore brought back is left alone."""
    made = owner_api.course_with_question()
    course = uuid.UUID(made["course_id"])
    second = uuid.UUID(_course(owner_api, "Kept by a restore"))
    owner = _owner_id()
    removed.record("delete_now", "courses", [(course, owner), (second, owner)])
    removed.mark_restored("courses", [second])

    done = removed.apply()
    assert done["courses"] > 1  # the course and what hangs on it
    with new_session() as db:
        assert db.get(Course, course) is None
        assert db.scalar(select(Concept.id).where(Concept.course_id == course)) is None
        assert db.get(Course, second) is not None
    assert removed.apply() == {}  # nothing left to do


def test_delete_now_rolls_back_if_the_journal_cannot_be_written(
    owner_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    course = _course(owner_api)
    _delete_course(owner_api, course, "Biology 101")

    def unavailable(*_args: Any) -> None:
        raise OSError("simulated journal disk failure")

    monkeypatch.setattr(removed, "record", unavailable)
    with pytest.raises(OSError, match="journal disk failure"):
        owner_api.post("/deleted/purge", {"confirm": "delete", "items": [{"type": "course", "id": course}]})
    assert [item["id"] for item in owner_api.get("/deleted").json()["items"]] == [course]


def test_a_deleted_account_that_comes_back_is_removed_again(owner_api: Api) -> None:
    api, user = _learner()
    _upload(api, _course(api, "Mine"))
    removed.record("account_deleted", "users", [(user.id, user.id)])
    assert removed.apply()["users"] >= 1
    with new_session() as db:
        assert db.get(User, user.id) is None
        assert db.scalar(select(Source.id)) is None
    assert owner_api.get("/auth/session").status_code == 200


def test_the_list_keeps_entries_only_as_long_as_a_backup_can_hold_them(frozen: FrozenClock) -> None:
    removed.record("expired", "notes", [(uuid.uuid4(), None)])
    frozen.advance(days=removed.keep_days() - 1)
    fresh = uuid.uuid4()
    removed.record("expired", "notes", [(fresh, None)])
    removed.mark_restored("notes", [uuid.uuid4()])  # cancels nothing on the list: dropped
    assert removed.trim() == 1  # the restored mark had nothing to cancel
    frozen.advance(days=2)
    assert removed.trim() == 1  # the first entry is older than any backup now
    assert [e["id"] for e in _lines()] == [str(fresh)]
    assert removed.view()["by_reason"]["expired"] == 1


def test_an_unreadable_line_is_skipped_not_fatal() -> None:
    path = get_settings().removed_list_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json\n", encoding="utf-8")
    removed.record("expired", "notes", [(uuid.uuid4(), None)])
    assert len(removed.current()) == 1
    assert removed.apply() == {}


def _owner_id() -> uuid.UUID:
    with new_session() as db:
        user_id = db.scalar(select(User.id).where(User.username == "owner"))
    assert user_id is not None
    return user_id


def test_each_removal_refreshes_the_copy_on_the_backup_disk(
    settings: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-17: the copy kept with the backups is current after every removal, not only after the
    next nightly backup, so losing the data disk loses no removal. Only into a folder that held a good backup."""
    root = tmp_path / "backups"
    monkeypatch.setattr(settings, "backup_enabled", True)
    monkeypatch.setattr(settings, "backup_dir", root)
    copy = root / backup.JOURNAL_COPY
    row = uuid.uuid4()

    removed.record("delete_now", "courses", [(row, None)])  # no good backup in that folder yet: nothing is created
    assert not root.exists()

    root.mkdir()
    (root / backup.FOLDER_MARKER).write_text(json.dumps({"id": str(uuid.uuid4())}), encoding="utf-8")
    second = uuid.uuid4()
    removed.record("expired", "sources", [(second, None)])
    assert copy.read_bytes() == get_settings().removed_list_file.read_bytes()
    assert {str(row), str(second)} <= {json.loads(x).get("id") for x in copy.read_text(encoding="utf-8").splitlines()}

    monkeypatch.setattr(backup, "folder_missing", lambda: True)  # the backup disk is unplugged: left as it was
    before = copy.read_bytes()
    removed.record("expired", "sources", [(uuid.uuid4(), None)])
    assert copy.read_bytes() == before


def test_a_recovered_copy_is_read_without_making_a_lock_file_beside_it(tmp_path: Path, frozen: FrozenClock) -> None:
    """2026-12-17, from a restore rehearsal: the copy on the backup disk is read for a restore on a disk mounted
    read-only. Reading it must not need to write anything next to it."""
    removed.record("delete_now", "courses", [(uuid.uuid4(), None)])
    copy = tmp_path / "recovery" / "removed-for-good.jsonl"
    assert removed.copy_to(copy)
    entries, _ = removed.for_recovery(frozen.current + timedelta(minutes=1), copy)
    assert len(entries) == 1
    assert sorted(p.name for p in copy.parent.iterdir()) == ["removed-for-good.jsonl"]


def test_the_dialogs_name_the_longest_a_copy_can_stay(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup, "retention_days", lambda: 28)
    monkeypatch.setattr(offsite, "keep_days", lambda: None)
    assert removed.copies_days() == 28
    monkeypatch.setattr(offsite, "keep_days", lambda: 35)
    assert removed.copies_days() == 36  # and a day until the storage service cleans up
    monkeypatch.setattr(backup, "retention_days", lambda: None)
    assert removed.copies_days() is None
