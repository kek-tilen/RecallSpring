"""Reading Anki decks (F1, 2026-12-05): ``.apkg`` / ``.colpkg`` packages and Anki's text export. No database, no
model calls.

A package is a ZIP with the collection as SQLite: ``collection.anki21b`` (zstd-compressed, Anki 2.1.50+, schema 18:
note types, fields, templates and decks in their own tables) or ``collection.anki21`` / ``collection.anki2`` (older:
note types and decks as JSON in ``col``). Newer packages also hold a stub ``collection.anki2`` that only says
"please update", so the newest collection wins.

What comes out (:class:`Deck`): every card that can be a fact, as a short question and answer, or a reason it cannot:

- **Basic / Type in the answer:** the first field asks, the second answers. Short = an answer of at most
  ``SHORT_WORDS`` words, on one line, with no list or table; anything longer is a *long* note, kept as text for the
  learner's assistant to read, never a guessed fact.
- **Reversed** note types (two card templates): the reverse card asks the other way.
- **Cloze:** one fact per gap number: the text with that gap as ``[…]`` (or its hint), the gap's text as the answer.
- **Image Occlusion** and cards whose question is only a picture or a sound are *skipped* (counted, not imported).

The deck is untrusted input: sizes are bounded, the SQLite file is opened read-only with untrusted schemas off, only
SELECTs run, HTML is reduced to text (scripts and styles dropped, never rendered) and nothing in it is executed.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

SHORT_WORDS = 8
MAX_PROMPT = 500
MAX_ANSWER = 200
MAX_NOTES = 20_000
MAX_CARDS = 200_000  # rows of ``cards`` and ``revlog`` are bounded too, not only notes (2026-12-06)
MAX_REVIEWS = 2_000_000
MAX_COLLECTION_BYTES = 1024**3  # decompressed SQLite
MAX_TEXT_FILE_BYTES = 50 * 1024**2
MAX_FIELD_CHARS = 20_000
SKIP_TAGS = {"leech", "marked"}
COLLECTIONS = ("collection.anki21b", "collection.anki21", "collection.anki2")
CLOZE = re.compile(r"\{\{c(\d+)::(.*?)(?:::(.*?))?\}\}", re.S)
SOUND = re.compile(r"\[sound:[^\]]*\]")
REVLOG_TYPES = (0, 1, 2, 3)  # learn, review, relearn, filtered; not manual reschedules

Kind = Literal["short", "cloze", "long", "skip"]


class AnkiError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Card:
    """A fact to be: question, answer and the learner's own review history (epoch ms, passed)."""

    key: str  # "<note guid>:<card number>"
    prompt: str
    answer: str
    history: list[tuple[int, bool]] = field(default_factory=list)


@dataclass
class Note:
    guid: str
    deck: str  # "Parent::Child"
    kind: Kind
    tags: list[str]
    front: str  # the question side as text (for long notes and examples)
    back: str
    cards: list[Card] = field(default_factory=list)  # short: [forward]; cloze: one per gap
    reverse: Card | None = None  # reversed note types, when both sides are short
    reason: str | None = None  # why a note is skipped
    images: int = 0
    sounds: int = 0


@dataclass
class Deck:
    name: str
    notes: list[Note]
    has_history: bool
    images: int
    sounds: int


# --------------------------------------------------------------------------- HTML to text


class _Text(HTMLParser):
    BLOCK = {"br", "div", "p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.structured = False  # a list or a table: never a short answer
        self.images = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "img":
            self.images += 1
        elif tag in ("ul", "ol", "table"):
            self.structured = True
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "li":
            self.out.append("- ")
        elif tag == "td" or tag == "th":
            self.out.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


@dataclass(frozen=True)
class Field:
    text: str
    structured: bool
    images: int
    sounds: int


def to_text(html: str) -> Field:
    """Readable text of an Anki field: tags removed, line breaks kept, sounds and pictures counted."""
    raw = html[:MAX_FIELD_CHARS]
    sounds = len(SOUND.findall(raw))
    parser = _Text()
    parser.feed(SOUND.sub("", raw))
    parser.close()
    text = "".join(parser.out).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return Field(text=text, structured=parser.structured, images=parser.images, sounds=sounds)


def is_short(f: Field) -> bool:
    return (
        bool(f.text)
        and not f.structured
        and "\n" not in f.text
        and len(f.text) <= MAX_ANSWER
        and len(f.text.split()) <= SHORT_WORDS
    )


def _prompt_ok(f: Field) -> bool:
    return bool(f.text) and len(f.text) <= MAX_PROMPT


# --------------------------------------------------------------------------- cloze


def cloze_numbers(text: str) -> list[int]:
    return sorted({int(m.group(1)) for m in CLOZE.finditer(text)})


def cloze_card(text: str, n: int) -> tuple[str, str]:
    """The question with gap ``n`` hidden (its hint shown, if any) and the other gaps filled in, and the answer."""
    answers: list[str] = []

    def fill(m: re.Match[str]) -> str:
        if int(m.group(1)) == n:
            answers.append(m.group(2).strip())
            hint = (m.group(3) or "").strip()
            return f"[{hint}]" if hint else "[…]"
        return m.group(2)

    prompt = CLOZE.sub(fill, text)
    return re.sub(r"[ \t]+", " ", prompt).strip(), "; ".join(a for a in answers if a)


# --------------------------------------------------------------------------- notes to cards


@dataclass
class _NoteType:
    cloze: bool
    templates: int
    type_in: bool
    occlusion: bool


def _tags(raw: str) -> list[str]:
    out = []
    for t in raw.split():
        leaf = t.split("::")[-1].strip()
        if leaf and leaf.lower() not in SKIP_TAGS and leaf not in out:
            out.append(leaf)
    return out


def build_note(
    guid: str,
    deck: str,
    fields: list[str],
    tags: str,
    nt: _NoteType,
    card_ords: set[int],
    history: dict[int, list[tuple[int, bool]]],
) -> Note:
    """One Anki note as the facts it can give, or the reason it cannot."""
    texts = [to_text(f) for f in fields]
    images = sum(t.images for t in texts)
    sounds = sum(t.sounds for t in texts)
    front = texts[0] if texts else Field("", False, 0, 0)
    back = next((t for t in texts[1:] if t.text), Field("", False, 0, 0))
    note = Note(
        guid=guid,
        deck=deck,
        kind="long",
        tags=_tags(tags),
        front=front.text,
        back=back.text,
        images=images,
        sounds=sounds,
    )
    if nt.occlusion or any("image-occlusion:" in f for f in fields):
        note.kind, note.reason = "skip", "Image Occlusion"
        return note
    if nt.cloze or (fields and CLOZE.search(front.text)):
        note.kind = "cloze"
        # Anki's own numbering: card n hides gap n + 1; only gaps that have a card in the deck
        numbers = cloze_numbers(front.text)
        for num in numbers:
            if card_ords and (num - 1) not in card_ords:
                continue
            prompt, answer = cloze_card(front.text, num)
            short = Field(answer, False, 0, 0)
            if not prompt or len(prompt) > MAX_PROMPT or not is_short(short):
                continue
            note.cards.append(
                Card(key=f"{guid}:{num - 1}", prompt=prompt, answer=answer, history=history.get(num - 1, []))
            )
        if not note.cards:
            note.kind = "long" if front.text else "skip"
            note.reason = None if front.text else "Only a picture or a sound"
            note.back = "" if note.kind == "long" else note.back
            if note.kind == "long":
                note.front = CLOZE.sub(lambda m: m.group(2), front.text)
        return note
    if not front.text:
        note.kind, note.reason = "skip", "Only a picture or a sound"
        return note
    if _prompt_ok(front) and is_short(back):
        note.kind = "short"
        note.cards.append(Card(key=f"{guid}:0", prompt=front.text, answer=back.text, history=history.get(0, [])))
        if nt.templates > 1 and (not card_ords or 1 in card_ords) and is_short(front) and _prompt_ok(back):
            note.reverse = Card(key=f"{guid}:1", prompt=back.text, answer=front.text, history=history.get(1, []))
    return note


# --------------------------------------------------------------------------- packages


def _read_varint(data: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while i < len(data):
        b = data[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
        if shift > 63:
            break
    return value, i


def _notetype_kind(config: bytes | None) -> int:
    """Field 1 of Anki's NotetypeConfig protobuf: 0 normal, 1 cloze (absent = normal)."""
    data = config or b""
    i = 0
    while i < len(data):
        tag, i = _read_varint(data, i)
        num, wire = tag >> 3, tag & 7
        if num == 1 and wire == 0:
            return _read_varint(data, i)[0]
        if wire == 0:
            _, i = _read_varint(data, i)
        elif wire == 2:
            length, i = _read_varint(data, i)
            i += length
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        else:
            break
    return 0


def _decompress(data: zipfile.ZipFile, info: zipfile.ZipInfo, out: Path) -> None:
    import zstandard

    reader = zstandard.ZstdDecompressor().stream_reader(data.open(info))
    written = 0
    with out.open("wb") as fh:
        while chunk := reader.read(1024 * 1024):
            written += len(chunk)
            if written > MAX_COLLECTION_BYTES:
                raise AnkiError("deck_too_large", "This deck is too large to import.")
            fh.write(chunk)


def _extract(zf: zipfile.ZipFile, workdir: Path) -> Path:
    names = {i.filename: i for i in zf.infolist()}
    for name in COLLECTIONS:
        info = names.get(name)
        if info is None:
            continue
        out = workdir / "collection.sqlite"
        if name.endswith("21b"):
            _decompress(zf, info, out)
        else:
            if info.file_size > MAX_COLLECTION_BYTES:
                raise AnkiError("deck_too_large", "This deck is too large to import.")
            with zf.open(info) as src, out.open("wb") as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
        return out
    raise AnkiError(
        "not_an_anki_deck",
        "This file has no Anki collection inside. In Anki choose File › Export › Anki Deck Package (.apkg).",
    )


def _open(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    con.execute("PRAGMA trusted_schema = OFF")
    con.execute("PRAGMA query_only = ON")
    return con


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _note_types(con: sqlite3.Connection, tables: set[str]) -> dict[int, _NoteType]:
    out: dict[int, _NoteType] = {}
    if "notetypes" in tables:
        templates: dict[int, list[bytes]] = {}
        rows = con.execute("SELECT ntid, config FROM templates") if "templates" in tables else []
        for ntid, cfg in rows:
            templates.setdefault(int(ntid), []).append(bytes(cfg or b""))
        for ntid, name, cfg in con.execute("SELECT id, name, config FROM notetypes"):
            tmpls = templates.get(int(ntid), [])
            out[int(ntid)] = _NoteType(
                cloze=_notetype_kind(bytes(cfg or b"")) == 1,
                templates=len(tmpls),
                type_in=any(b"{{type:" in t for t in tmpls),
                occlusion="image occlusion" in str(name).lower(),
            )
        return out
    if "col" not in tables:
        return out
    row = con.execute("SELECT models FROM col").fetchone()
    for ntid, m in (json.loads(row[0]) if row and row[0] else {}).items():
        tmpls = m.get("tmpls") or []
        out[int(ntid)] = _NoteType(
            cloze=m.get("type") == 1,
            templates=len(tmpls),
            type_in=any("{{type:" in (t.get("qfmt") or "") for t in tmpls),
            occlusion="image occlusion" in str(m.get("name", "")).lower(),
        )
    return out


def _decks(con: sqlite3.Connection, tables: set[str]) -> dict[int, str]:
    if "decks" in tables:
        return {int(i): str(n).replace("\x1f", "::") for i, n in con.execute("SELECT id, name FROM decks")}
    if "col" not in tables:
        return {}
    row = con.execute("SELECT decks FROM col").fetchone()
    return {int(i): str(d.get("name", "")) for i, d in (json.loads(row[0]) if row and row[0] else {}).items()}


def _deck_name(names: list[str]) -> str:
    """The deck's name: the common parent of its notes' decks, or the only deck."""
    if not names:
        return "Anki deck"
    parts = [n.split("::") for n in names]
    common: list[str] = []
    for level in zip(*parts, strict=False):
        if len(set(level)) != 1:
            break
        common.append(level[0])
    return "::".join(common) if common else "Anki deck"


def read_collection(path: Path) -> Deck:
    con = _open(path)
    try:
        tables = _tables(con)
        if not {"notes", "cards"} <= tables:
            raise AnkiError("not_an_anki_deck", "This file is not an Anki collection.")
        types = _note_types(con, tables)
        decks = _decks(con, tables)
        count = con.execute("SELECT count(*) FROM notes").fetchone()[0]
        if count > MAX_NOTES:
            raise AnkiError(
                "deck_too_large", f"This deck has {count} notes; up to {MAX_NOTES:,} can be imported at once."
            )
        too_many = con.execute("SELECT count(*) FROM cards").fetchone()[0] > MAX_CARDS or (
            "revlog" in tables and con.execute("SELECT count(*) FROM revlog").fetchone()[0] > MAX_REVIEWS
        )
        if too_many:
            raise AnkiError("deck_too_large", "This deck has too many cards or reviews to import at once.")
        cards: dict[int, dict[int, int]] = {}  # note id -> card ord -> card id
        card_deck: dict[int, int] = {}
        for cid, nid, did, odid, ord_ in con.execute("SELECT id, nid, did, odid, ord FROM cards"):
            cards.setdefault(int(nid), {})[int(ord_)] = int(cid)
            card_deck.setdefault(int(nid), int(odid or did))
        history: dict[int, list[tuple[int, bool]]] = {}
        if "revlog" in tables:
            for cid, ms, ease, kind in con.execute("SELECT cid, id, ease, type FROM revlog ORDER BY id"):
                if int(kind) in REVLOG_TYPES and int(ease) >= 1:
                    history.setdefault(int(cid), []).append((int(ms), int(ease) > 1))
        notes: list[Note] = []
        for nid, guid, mid, tags, flds in con.execute("SELECT id, guid, mid, tags, flds FROM notes ORDER BY id"):
            nt = types.get(int(mid), _NoteType(cloze=False, templates=1, type_in=False, occlusion=False))
            by_ord = cards.get(int(nid), {})
            hist = {o: history.get(c, []) for o, c in by_ord.items()}
            deck = decks.get(card_deck.get(int(nid), 0), "")
            notes.append(build_note(str(guid), deck, str(flds).split("\x1f"), str(tags or ""), nt, set(by_ord), hist))
    finally:
        con.close()
    return _finish(notes, has_history=bool(history))


def _finish(notes: list[Note], *, has_history: bool) -> Deck:
    if not notes:
        raise AnkiError("deck_empty", "This deck has no notes.")
    names = sorted({n.deck for n in notes if n.deck})
    used = any(c.history for n in notes for c in [*n.cards, *([n.reverse] if n.reverse else [])])
    return Deck(
        name=_deck_name(names),
        notes=notes,
        has_history=has_history and used,
        images=sum(n.images for n in notes),
        sounds=sum(n.sounds for n in notes),
    )


def read_package(path: Path) -> Deck:
    """An ``.apkg`` or ``.colpkg`` file."""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise AnkiError("not_an_anki_deck", "This is not an Anki deck package.") from exc
    with zf, tempfile.TemporaryDirectory(prefix="anki-") as tmp:
        db = _extract(zf, Path(tmp))
        try:
            return read_collection(db)
        except sqlite3.DatabaseError as exc:
            raise AnkiError("not_an_anki_deck", "The collection inside this file cannot be read.") from exc


# --------------------------------------------------------------------------- text export


SEPARATORS = {"tab": "\t", "comma": ",", "semicolon": ";", "pipe": "|", "space": " ", "colon": ":"}


def _text_rows(raw: str) -> tuple[dict[str, str], Iterator[list[str]]]:
    headers: dict[str, str] = {}
    lines = raw.splitlines()
    body_start = 0
    for n, line in enumerate(lines):
        if not line.startswith("#"):
            body_start = n
            break
        key, _, value = line[1:].partition(":")
        headers[key.strip().lower()] = value.strip()
        body_start = n + 1
    sep = headers.get("separator", "tab")
    delimiter = SEPARATORS.get(sep.lower(), sep[:1] or "\t")
    rows = csv.reader(io.StringIO("\n".join(lines[body_start:])), delimiter=delimiter)
    return headers, rows


def read_text(path: Path, deck_name: str) -> Deck:
    """Anki's "Notes in Plain Text" export (or any tab-separated question/answer file)."""
    if path.stat().st_size > MAX_TEXT_FILE_BYTES:
        raise AnkiError("deck_too_large", "This file is too large to import.")
    raw = path.read_bytes().decode("utf-8-sig", errors="replace")
    headers, rows = _text_rows(raw)

    def col(name: str) -> int | None:
        v = headers.get(f"{name} column")
        return int(v) - 1 if v and v.isdigit() and int(v) > 0 else None

    special = {c for c in (col("guid"), col("notetype"), col("deck"), col("tags")) if c is not None}
    notes: list[Note] = []
    for row in rows:
        if not any(cell.strip() for cell in row):
            continue
        if len(notes) >= MAX_NOTES:
            raise AnkiError("deck_too_large", f"Up to {MAX_NOTES:,} notes can be imported at once.")
        fields = [c for i, c in enumerate(row) if i not in special]
        guid_col, deck_col, tags_col = col("guid"), col("deck"), col("tags")
        guid = row[guid_col] if guid_col is not None and guid_col < len(row) else ""
        if not guid:
            guid = "t-" + hashlib.sha256((fields[0] if fields else "").encode()).hexdigest()[:20]
        deck = row[deck_col] if deck_col is not None and deck_col < len(row) else deck_name
        tags = row[tags_col] if tags_col is not None and tags_col < len(row) else ""
        nt = _NoteType(cloze=False, templates=1, type_in=False, occlusion=False)
        notes.append(build_note(guid, deck, fields, tags, nt, set(), {}))
    return _finish(notes, has_history=False)


def read(path: Path, filename: str) -> Deck:
    lower = filename.lower()
    if lower.endswith((".txt", ".csv", ".tsv")):
        return read_text(path, Path(filename).stem or "Anki deck")
    return read_package(path)
