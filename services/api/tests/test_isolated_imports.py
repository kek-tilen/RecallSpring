"""Anki decks and ChatGPT exports are read in a separate process with a timeout (2026-12-06), and the deck reader
bounds every table it reads, so a hostile file fails its own import instead of taking the API down."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest

from recallspring_api.config import get_settings
from recallspring_api.errors import ApiError
from recallspring_api.ingest import anki, extract, isolated
from recallspring_api.services import anki_import

from .anki_decks import apkg, legacy_collection
from .conftest import Api
from .test_anki_import import stage


def _child(task: str, args: dict[str, Any], tmp: Path) -> dict[str, Any]:
    """What the separate process writes, run here (the child imports the installed package, not this tree)."""
    args_file, out_file = tmp / "args.json", tmp / "out.json"
    args_file.write_text(json.dumps(args), encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        # The memory cap is for the child's own process; here it would stay on the whole test run (2026-12-21).
        mp.setattr(extract, "_limit_memory", lambda: None)
        assert isolated.main(["isolated", task, str(args_file), str(out_file), str(tmp)]) == 0
    return json.loads(out_file.read_text(encoding="utf-8"))


def test_the_child_writes_the_deck_or_its_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)  # the child sets it for its own process
    deck = _child("anki", {"path": str(apkg(tmp_path)), "filename": "deck.apkg", "max_plan_bytes": 10**7}, tmp_path)
    assert deck["ok"]["notes"] and deck["ok"]["deck"] == "Spanish A2"
    bad = tmp_path / "bad.apkg"
    bad.write_bytes(b"not a zip")
    refused = _child("anki", {"path": str(bad), "filename": "bad.apkg", "max_plan_bytes": 10**7}, tmp_path)
    assert refused == {"error": {"status": 422, "code": "not_an_anki_deck", "message": refused["error"]["message"]}}


@pytest.mark.parametrize(
    ("outcome", "code"),
    [("timeout", "import_timeout"), ("crash", "import_unreadable"), ("no_output", "import_unreadable")],
)
def test_a_child_that_does_not_finish_fails_only_its_import(
    monkeypatch: pytest.MonkeyPatch, outcome: str, code: str
) -> None:
    monkeypatch.setattr(get_settings(), "extraction_isolation", "subprocess")

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert cmd[1] == "-I" and kwargs["timeout"] == get_settings().import_timeout_seconds
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 1 if outcome == "crash" else 0, b"", b"")

    monkeypatch.setattr(isolated.subprocess, "run", fake_run)
    with pytest.raises(ApiError) as failed:
        isolated.run("anki", {"path": "x", "filename": "x.apkg", "max_plan_bytes": 1})
    assert failed.value.status == 422 and failed.value.code == code
    assert not list((get_settings().storage_dir / "tmp").glob("isolated-*"))  # its files are removed


def test_the_child_answer_is_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "extraction_isolation", "subprocess")

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        Path(cmd[6]).write_text(json.dumps({"error": {"status": 413, "code": "deck_too_large", "message": "Big."}}))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(isolated.subprocess, "run", fake_run)
    with pytest.raises(ApiError) as refused:
        isolated.run("anki", {})
    assert refused.value.status == 413 and refused.value.code == "deck_too_large"


def test_too_many_cards_or_reviews_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "c.sqlite"
    legacy_collection(db)
    assert anki.read_collection(db).notes
    monkeypatch.setattr(anki, "MAX_REVIEWS", 1)
    with pytest.raises(anki.AnkiError) as reviews:
        anki.read_collection(db)
    assert reviews.value.code == "deck_too_large"
    monkeypatch.setattr(anki, "MAX_REVIEWS", 10**6)
    monkeypatch.setattr(anki, "MAX_CARDS", 1)
    with pytest.raises(anki.AnkiError) as cards:
        anki.read_collection(db)
    assert cards.value.code == "deck_too_large"


def test_a_view_where_a_table_should_be_is_not_read(tmp_path: Path) -> None:
    db = tmp_path / "c.sqlite"
    legacy_collection(db)
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE col RENAME TO col_old")
    con.execute(  # a view that never ends if it is ever read
        "CREATE VIEW col AS WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) "
        "SELECT n AS id, '' AS models, '' AS decks FROM r"
    )
    con.commit()
    con.close()
    deck = anki.read_collection(db)  # note types and deck names unknown, notes still read
    assert deck.notes


def test_a_plan_too_large_to_keep_is_refused(owner_api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anki_import, "MAX_PLAN_BYTES", 200)
    r = stage(owner_api, apkg(tmp_path))
    assert r.status_code == 413 and r.json()["code"] == "deck_too_large"
