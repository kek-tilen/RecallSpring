"""Small Anki packages for tests, built the way Anki stores them: the older JSON schema (``collection.anki21``) and
schema 18 compressed with zstd (``collection.anki21b``, with the stub ``collection.anki2`` newer Anki adds)."""

from __future__ import annotations

import json
import sqlite3
import zipfile
from pathlib import Path

import zstandard

BASIC, REVERSED, CLOZE = 1001, 1002, 1003
DECK_FOOD, DECK_VERBS = 11, 12
DAY_MS = 86_400_000
T0 = 1_764_000_000_000  # 2025-11-24 in ms

NOTES = [
    # id, guid, note type, deck, tags, fields
    (1, "g-spoon", BASIC, DECK_FOOD, "food marked", ["la cuchara", "the spoon"]),
    (2, "g-drink", REVERSED, DECK_FOOD, "", ["el vaso", "the glass"]),
    (3, "g-cloze", CLOZE, DECK_VERBS, "verbs", ["Yo {{c1::tomo}} café por la {{c2::mañana::time of day}}.", ""]),
    (4, "g-long", BASIC, DECK_VERBS, "", ["When is the subjunctive used?", "<ul><li>wishes</li><li>doubt</li></ul>"]),
    (5, "g-pic", BASIC, DECK_FOOD, "", ['<img src="apple.jpg">', "the apple"]),
    (6, "g-io", CLOZE, DECK_FOOD, "", ["{{c1::image-occlusion:rect:left=.1}}", ""]),
]
# card id, note id, ord
CARDS = [(101, 1, 0), (102, 2, 0), (103, 2, 1), (104, 3, 0), (105, 3, 1), (106, 4, 0), (107, 5, 0), (108, 6, 0)]
# the learner's reviews of the spoon: a miss, then Good twice (two the same day: only the first counts)
REVLOG = [(T0, 101, 1, 0), (T0 + 1000, 101, 3, 0), (T0 + DAY_MS, 101, 3, 1), (T0 + 3 * DAY_MS, 101, 4, 1)]


def _common(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, guid TEXT, mid INTEGER, mod INTEGER, usn INTEGER, "
        "tags TEXT, flds TEXT, sfld TEXT, csum INTEGER, flags INTEGER, data TEXT)"
    )
    con.execute(
        "CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, ord INTEGER, mod INTEGER, "
        "usn INTEGER, type INTEGER, queue INTEGER, due INTEGER, ivl INTEGER, factor INTEGER, reps INTEGER, "
        "lapses INTEGER, left INTEGER, odue INTEGER, odid INTEGER, flags INTEGER, data TEXT)"
    )
    con.execute(
        "CREATE TABLE revlog (id INTEGER PRIMARY KEY, cid INTEGER, usn INTEGER, ease INTEGER, ivl INTEGER, "
        "lastIvl INTEGER, factor INTEGER, time INTEGER, type INTEGER)"
    )
    for nid, guid, mid, _did, tags, flds in NOTES:
        con.execute(
            "INSERT INTO notes VALUES (?,?,?,0,0,?,?,'',0,0,'')", (nid, guid, mid, f" {tags} ", "\x1f".join(flds))
        )
    deck_of = {nid: did for nid, _, _, did, _, _ in NOTES}
    for cid, nid, ord_ in CARDS:
        con.execute("INSERT INTO cards VALUES (?,?,?,?,0,0,0,0,0,0,0,0,0,0,0,0,0,'')", (cid, nid, deck_of[nid], ord_))


def _with_history(con: sqlite3.Connection, history: bool) -> None:
    if history:
        for ms, cid, ease, kind in REVLOG:
            con.execute("INSERT INTO revlog VALUES (?,?,0,?,0,0,0,0,?)", (ms, cid, ease, kind))


def legacy_collection(path: Path, *, history: bool = True) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE col (id INTEGER PRIMARY KEY, models TEXT, decks TEXT)")
    models = {
        str(BASIC): {"name": "Basic", "type": 0, "tmpls": [{"qfmt": "{{Front}}"}]},
        str(REVERSED): {
            "name": "Basic (and reversed card)",
            "type": 0,
            "tmpls": [{"qfmt": "{{Front}}"}, {"qfmt": "{{Back}}"}],
        },
        str(CLOZE): {"name": "Cloze", "type": 1, "tmpls": [{"qfmt": "{{cloze:Text}}"}]},
    }
    decks = {str(DECK_FOOD): {"name": "Spanish A2::Food"}, str(DECK_VERBS): {"name": "Spanish A2::Verbs"}}
    con.execute("INSERT INTO col VALUES (1, ?, ?)", (json.dumps(models), json.dumps(decks)))
    _common(con)
    _with_history(con, history)
    con.commit()
    con.close()


def schema18_collection(path: Path, *, history: bool = True) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE col (id INTEGER PRIMARY KEY)")
    con.execute(
        "CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
    )
    con.execute(
        "CREATE TABLE templates (ntid INTEGER, ord INTEGER, name TEXT, mtime_secs INTEGER, usn INTEGER, config BLOB)"
    )
    con.execute(
        "CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT, mtime_secs INTEGER, usn INTEGER, "
        "common BLOB, kind BLOB)"
    )
    # NotetypeConfig field 1 (kind) = 1 for cloze; a normal note type leaves it out
    con.execute("INSERT INTO notetypes VALUES (?, 'Basic', 0, 0, ?)", (BASIC, b"\x1a\x02ab"))
    con.execute("INSERT INTO notetypes VALUES (?, 'Basic (and reversed card)', 0, 0, ?)", (REVERSED, b""))
    con.execute("INSERT INTO notetypes VALUES (?, 'Cloze', 0, 0, ?)", (CLOZE, b"\x08\x01"))
    for ntid, n in ((BASIC, 1), (REVERSED, 2), (CLOZE, 1)):
        for o in range(n):
            con.execute("INSERT INTO templates VALUES (?, ?, 'Card', 0, 0, ?)", (ntid, o, b"\x0a\x09{{Front}}"))
    con.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'', x'')", (DECK_FOOD, "Spanish A2\x1fFood"))
    con.execute("INSERT INTO decks VALUES (?, ?, 0, 0, x'', x'')", (DECK_VERBS, "Spanish A2\x1fVerbs"))
    _common(con)
    _with_history(con, history)
    con.commit()
    con.close()


def apkg(tmp: Path, *, modern: bool = True, history: bool = True, name: str = "deck.apkg") -> Path:
    db = tmp / ("c18.sqlite" if modern else "c.sqlite")
    db.unlink(missing_ok=True)
    (schema18_collection if modern else legacy_collection)(db, history=history)
    out = tmp / name
    with zipfile.ZipFile(out, "w") as zf:
        if modern:
            zf.writestr("collection.anki21b", zstandard.ZstdCompressor().compress(db.read_bytes()))
            stub = tmp / "stub.sqlite"
            stub.unlink(missing_ok=True)
            con = sqlite3.connect(stub)
            con.execute("CREATE TABLE col (id INTEGER)")
            con.close()
            zf.write(stub, "collection.anki2")
            zf.writestr("media", zstandard.ZstdCompressor().compress(b""))
        else:
            zf.write(db, "collection.anki21")
            zf.writestr("media", "{}")
    return out
