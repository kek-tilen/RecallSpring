"""Importing an Anki deck (F1, 2026-12-05; mockup ``anki-import``).

1. **Stage** (``POST /imports/anki``): the file is read at once (``ingest/anki.py``) and removed; only the plan stays,
   ``storage_dir/anki/<user>/<import id>/plan.json`` (the questions and answers as text), until the learner imports
   it, discards it or ``import_retention_days`` pass. The view says what RecallSpring will make, with examples, and
   whether the same deck was imported before (by Anki's note ids).
2. **Import:** short answers, type-in answers and cloze gaps become facts in the course or interest the learner
   chose (per sub-deck when they chose that). Long answers go into one Markdown source per course, for the
   learner's assistant to read; nothing is graded from them. Reversed cards only when asked. The learner's own Anki
   history only when asked: the first review of each local day is saved as an ``anki`` answer and the fact's
   FSRS-6 schedule is replayed from it (Again is a miss; Hard, Good and Easy a pass).
3. **Update:** the same deck again updates the facts made from it (new text, same schedule) and adds new cards
   next to them; cards removed in Anki are kept here. History is used only for the facts it adds.

No model call; nothing in the deck is executed or rendered as HTML.
"""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..config import get_settings
from ..errors import ApiError, not_found
from ..ingest import anki, isolated
from ..ingest.storage import StorageError, sanitize_filename, spool, spool_bytes
from ..models import Course, Fact, FactAnswer, User
from . import facts as fact_svc
from .events import audit, learning_event
from .ownership import owned
from .sources import create_source

log = logging.getLogger(__name__)

PLAN_VERSION = 1
HISTORY_CHECK = "anki-import-v1"
EXAMPLES = 3
ORIGIN = "anki"
MAX_PLAN_BYTES = 64 * 1024**2


def _root() -> Path:
    return get_settings().storage_dir / "anki"


def _dir(user_id: uuid.UUID, import_id: uuid.UUID) -> Path:
    return _root() / str(user_id) / str(import_id)


def _card(c: anki.Card) -> dict[str, Any]:
    return {"key": c.key, "prompt": c.prompt, "answer": c.answer, "history": [[ms, ok] for ms, ok in c.history]}


def _note(n: anki.Note) -> dict[str, Any]:
    return {
        "guid": n.guid,
        "deck": n.deck,
        "kind": n.kind,
        "tags": n.tags,
        "front": n.front,
        "back": n.back,
        "cards": [_card(c) for c in n.cards],
        "reverse": _card(n.reverse) if n.reverse else None,
        "reason": n.reason,
    }


def parse_deck(path: Path, filename: str, max_plan_bytes: int) -> dict[str, Any]:
    """The plan's deck part; runs in the separate process. A plan larger than ``max_plan_bytes`` is refused, so the
    API never loads a huge one."""
    deck = anki.read(path, filename)
    parts = {
        "deck": deck.name,
        "images": deck.images,
        "sounds": deck.sounds,
        "has_history": deck.has_history,
        "notes": [_note(n) for n in deck.notes],
    }
    if len(json.dumps(parts, ensure_ascii=False).encode("utf-8")) > max_plan_bytes:
        raise anki.AnkiError("deck_too_large", "This deck holds too much text to import at once.")
    return parts


def _read_plan(user_id: uuid.UUID, import_id: uuid.UUID) -> dict[str, Any]:
    path = _dir(user_id, import_id) / "plan.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise not_found("Anki import") from exc
    if datetime.fromisoformat(plan["expires_at"]) < clock.now():
        shutil.rmtree(path.parent, ignore_errors=True)
        raise not_found("Anki import")
    return plan


# --------------------------------------------------------------------------- staging


def stage(db: Session, user: User, stream: Any, filename: str, request_id: str | None) -> dict[str, Any]:
    settings = get_settings()
    name = sanitize_filename(filename or "deck.apkg")
    if not name.lower().endswith((".apkg", ".colpkg", ".txt", ".csv", ".tsv")):
        raise ApiError(415, "not_an_anki_deck", "Choose an Anki deck: an .apkg file, or Anki's text export (.txt).")
    try:
        tmp, sha256, size = spool(stream, settings.max_import_bytes)
    except StorageError as exc:
        raise ApiError(413, "file_too_large", "The file is too large (RS_MAX_IMPORT_BYTES).") from exc
    try:  # read in a separate process (ingest/isolated.py): a deck is an untrusted file
        deck = isolated.run("anki", {"path": str(tmp), "filename": name, "max_plan_bytes": MAX_PLAN_BYTES})
    finally:
        tmp.unlink(missing_ok=True)  # the deck itself is not kept: only the text the plan needs
    import_id = uuid.uuid4()
    now = clock.now()
    plan = {
        "version": PLAN_VERSION,
        "id": str(import_id),
        "filename": name,
        "sha256": sha256,
        "size": size,
        **deck,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(days=settings.import_retention_days)).isoformat(),
    }
    root = _dir(user.id, import_id)
    root.mkdir(parents=True, exist_ok=True)
    (root / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    audit(
        db,
        actor_id=user.id,
        action="anki.staged",
        target_type="anki_import",
        target_id=import_id,
        details={"filename": name, "sha256": sha256, "notes": len(deck["notes"])},
        request_id=request_id,
    )
    return view(db, user, plan)


# --------------------------------------------------------------------------- viewing


def _subdecks(notes: list[dict[str, Any]], deck: str) -> list[dict[str, Any]]:
    counts = Counter(n["deck"] or deck for n in notes)
    return [{"name": name, "notes": count} for name, count in sorted(counts.items())]


def _match_course(courses: list[Course], deck_name: str) -> str | None:
    leaf = deck_name.split("::")[-1].casefold().strip()
    whole = deck_name.casefold().strip()
    for c in courses:
        if c.title.casefold().strip() in (leaf, whole):
            return str(c.id)
    return None


def _fact_cards(plan: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for n in plan["notes"] for c in n["cards"]]


def _existing(db: Session, user: User, keys: list[str]) -> dict[str, Fact]:
    out: dict[str, Fact] = {}
    for i in range(0, len(keys), 1000):
        chunk = keys[i : i + 1000]
        for f in db.scalars(
            select(Fact).where(Fact.user_id == user.id, Fact.anki_key.in_(chunk), Fact.deleted_at.is_(None))
        ):
            out.setdefault(f.anki_key or "", f)
    return out


def _previous(db: Session, user: User, plan: dict[str, Any]) -> dict[str, Any] | None:
    keys = [c["key"] for c in _fact_cards(plan)] + [n["reverse"]["key"] for n in plan["notes"] if n["reverse"]]
    found = _existing(db, user, keys)
    if not found:
        return None
    changed = sum(
        1
        for c in _fact_cards(plan)
        if c["key"] in found and (found[c["key"]].prompt, found[c["key"]].answer) != (c["prompt"], c["answer"])
    )
    new = sum(1 for c in _fact_cards(plan) if c["key"] not in found)
    guids = {n["guid"] for n in plan["notes"]}
    removed = 0
    for f in db.scalars(
        select(Fact).where(
            Fact.user_id == user.id,
            Fact.anki_key.is_not(None),
            Fact.deleted_at.is_(None),
            Fact.provenance["anki_deck"].astext == plan["deck"],
        )
    ):
        if (f.anki_key or "").rsplit(":", 1)[0] not in guids:
            removed += 1
    first = min(found.values(), key=lambda f: f.created_at)
    course = db.get(Course, first.course_id)
    return {
        "imported_on": first.created_at.date().isoformat(),
        "course_id": str(first.course_id),
        "course_title": course.title if course else None,
        "changed": changed,
        "new": new,
        "removed": removed,
    }


def view(db: Session, user: User, plan: dict[str, Any]) -> dict[str, Any]:
    notes = plan["notes"]
    by_kind: dict[str, list[dict[str, Any]]] = {"short": [], "cloze": [], "long": [], "skip": []}
    for n in notes:
        by_kind[n["kind"]].append(n)
    cloze_cards = [c for n in by_kind["cloze"] for c in n["cards"]]
    courses = list(
        db.scalars(select(Course).where(Course.user_id == user.id, Course.deleted_at.is_(None)).order_by(Course.title))
    )
    subdecks = _subdecks(notes, plan["deck"])
    for s in subdecks:
        s["suggested_course_id"] = _match_course(courses, s["name"])
    skipped = Counter(n["reason"] or "Other" for n in by_kind["skip"])
    return {
        "id": plan["id"],
        "filename": plan["filename"],
        "deck": plan["deck"],
        "notes": len(notes),
        "images": plan["images"],
        "sounds": plan["sounds"],
        "has_history": plan["has_history"],
        "subdecks": subdecks if len(subdecks) > 1 else [],
        "suggested_course_id": _match_course(courses, plan["deck"]),
        "counts": {
            "short": len(by_kind["short"]),
            "cloze_notes": len(by_kind["cloze"]),
            "cloze": len(cloze_cards),
            "long": len(by_kind["long"]),
            "skipped": len(by_kind["skip"]),
            "reversed": sum(1 for n in notes if n["reverse"]),
        },
        "facts": len(by_kind["short"]) + len(cloze_cards),
        "skipped_reasons": [{"reason": r, "notes": c} for r, c in skipped.most_common()],
        "examples": {
            "short": [
                {"prompt": c["prompt"], "answer": c["answer"]}
                for n in by_kind["short"][:EXAMPLES]
                for c in n["cards"][:1]
            ],
            "cloze": [{"prompt": c["prompt"], "answer": c["answer"]} for c in cloze_cards[:EXAMPLES]],
            "long": [{"prompt": n["front"][:200], "answer": n["back"][:300]} for n in by_kind["long"][:EXAMPLES]],
            "skipped": [
                {"prompt": n["front"][:200] or "(a picture)", "answer": n["reason"]} for n in by_kind["skip"][:EXAMPLES]
            ],
        },
        "previous": _previous(db, user, plan),
        "expires_at": plan["expires_at"],
    }


def get_view(db: Session, user: User, import_id: uuid.UUID) -> dict[str, Any]:
    return view(db, user, _read_plan(user.id, import_id))


# --------------------------------------------------------------------------- importing


def _group(note: dict[str, Any], split: bool) -> str | None:
    if note["tags"]:
        return note["tags"][0][:80]
    if split and note["deck"]:
        return note["deck"].split("::")[-1][:80]
    return None


def _history_days(history: list[list[Any]], tz: ZoneInfo) -> list[tuple[datetime, Any, bool]]:
    out = []
    for ms, ok in history:
        at = datetime.fromtimestamp(int(ms) / 1000, UTC)
        out.append((at, at.astimezone(tz).date(), bool(ok)))
    return out


def _add_history(db: Session, user: User, fact: Fact, history: list[list[Any]], tz: ZoneInfo) -> int:
    rows = _history_days(history, tz)
    firsts: dict[Any, tuple[datetime, bool]] = {}
    for at, day, ok in sorted(rows, key=lambda r: r[0]):
        firsts.setdefault(day, (at, ok))
    for day, (at, ok) in sorted(firsts.items()):
        db.add(
            FactAnswer(
                user_id=user.id,
                fact_id=fact.id,
                client_request_id=uuid.uuid4(),
                mode="anki",
                answer_text="",
                passed=ok,
                counted=True,
                local_date=day,
                check_version=HISTORY_CHECK,
                answered_at=at,
                decided_at=at,
            )
        )
    if firsts:
        fact.introduced_on = min(firsts)
        db.flush()
        fact_svc.refresh(db, fact)
    return len(firsts)


def _long_markdown(deck: str, notes: list[dict[str, Any]]) -> str:
    lines = [
        f"# {deck} (Anki)",
        "",
        "Long answers from an Anki deck, kept as they were for your assistant to read.",
        "",
    ]
    current = None
    for n in notes:
        if n["deck"] and n["deck"] != current and n["deck"] != deck:
            current = n["deck"]
            lines += [f"## {current.split('::')[-1]}", ""]
        lines += [f"### {n['front'].splitlines()[0][:200] if n['front'] else '(no question)'}", ""]
        rest = "\n".join(n["front"].splitlines()[1:]).strip()
        if rest:
            lines += [rest, ""]
        if n["back"]:
            lines += [n["back"], ""]
    return "\n".join(lines).strip() + "\n"


def run(
    db: Session,
    user: User,
    import_id: uuid.UUID,
    *,
    course_id: uuid.UUID | None,
    decks: dict[str, uuid.UUID] | None,
    reverse: bool,
    history: bool,
    update: bool,
    request_id: str | None,
    leave_out: list[str] | None = None,
) -> dict[str, Any]:
    plan = _read_plan(user.id, import_id)
    now = clock.now()
    tz = ZoneInfo(user.timezone)
    notes = plan["notes"]
    keys = [c["key"] for c in _fact_cards(plan)] + [n["reverse"]["key"] for n in notes if n["reverse"]]
    found = _existing(db, user, keys) if update else {}
    if update and not found:
        raise ApiError(409, "nothing_to_update", "This deck was not imported before; import it into a course instead.")

    # where each note goes
    subdecks = {s["name"] for s in _subdecks(notes, plan["deck"])}
    split = bool(decks) and len(subdecks) > 1
    left = set(leave_out or []) & subdecks if split else set()  # sub-decks the learner left out (2026-12-06)
    targets: dict[str, Course] = {}

    def course_of(cid: uuid.UUID) -> Course:
        key = str(cid)
        if key not in targets:
            targets[key] = owned(db, Course, cid, user.id)
        return targets[key]

    if update:
        by_deck = Counter()
        for n in notes:
            for c in n["cards"]:
                if c["key"] in found:
                    by_deck[(n["deck"], str(found[c["key"]].course_id))] += 1
        main = Counter(str(f.course_id) for f in found.values()).most_common(1)[0][0]
        deck_course = {}
        for (deck_name, cid), _ in by_deck.most_common():
            deck_course.setdefault(deck_name, cid)

        def where(note: dict[str, Any]) -> Course:
            return course_of(uuid.UUID(deck_course.get(note["deck"], main)))
    elif split:
        missing = sorted(subdecks - set(decks or {}) - left)
        if missing:
            raise ApiError(422, "deck_without_course", f"Choose a course or interest for {missing[0]}.")

        def where(note: dict[str, Any]) -> Course:
            return course_of((decks or {})[note["deck"] or plan["deck"]])
    else:
        target = course_id or (next(iter(decks.values())) if decks else None)
        if target is None:
            raise ApiError(422, "course_required", "Choose the course or interest these cards belong to.")

        def where(note: dict[str, Any]) -> Course:
            return course_of(target)

    provenance = {
        "origin": ORIGIN,
        "model": None,
        "model_reported_by": None,
        "anki_deck": plan["deck"],
        "import_id": plan["id"],
    }
    existing_prompts: dict[str, set[str]] = {}

    def prompts(course: Course) -> set[str]:
        key = str(course.id)
        if key not in existing_prompts:
            existing_prompts[key] = {
                fact_svc._key(p)  # noqa: SLF001 - the same duplicate check as facts.create
                for p in db.scalars(
                    select(Fact.prompt).where(
                        Fact.course_id == course.id, Fact.user_id == user.id, Fact.deleted_at.is_(None)
                    )
                )
            }
        return existing_prompts[key]

    created = updated = duplicates = replayed = 0
    order = 0

    def make(course: Course, note: dict[str, Any], card: dict[str, Any]) -> Fact | None:
        nonlocal created, duplicates, replayed, order
        k = fact_svc._key(card["prompt"])  # noqa: SLF001
        if k in prompts(course):
            duplicates += 1
            return None
        prompts(course).add(k)
        fact = Fact(
            created_at=now + timedelta(microseconds=order),  # the deck's order
            user_id=user.id,
            course_id=course.id,
            group_name=_group(note, split),
            prompt=card["prompt"],
            answer=card["answer"],
            accepted=[],
            anki_key=card["key"],
            source_refs=[],
            provenance=provenance,
        )
        order += 1
        db.add(fact)
        created += 1
        if history and card["history"]:
            db.flush()
            replayed += 1 if _add_history(db, user, fact, card["history"], tz) else 0
        return fact

    long_by_course: dict[str, list[dict[str, Any]]] = {}
    for note in notes:
        if note["kind"] == "skip":
            continue
        if left and (note["deck"] or plan["deck"]) in left:
            continue
        course = where(note)
        if note["kind"] == "long":
            if not update:
                long_by_course.setdefault(str(course.id), []).append(note)
            continue
        for card in note["cards"]:
            old = found.get(card["key"])
            if old is not None:
                if (old.prompt, old.answer) != (card["prompt"], card["answer"]):
                    old.prompt, old.answer = card["prompt"], card["answer"]
                    updated += 1
                continue
            forward = make(course, note, card)
            rev = note["reverse"]
            if reverse and rev and forward is not None and rev["key"] not in found:
                back = make(course, note, rev)
                if back is not None:
                    db.flush()
                    forward.pair_id, back.pair_id = back.id, forward.id

    sources = []
    for cid, long_notes in long_by_course.items():
        course = targets[cid]
        text = _long_markdown(plan["deck"] if not split else long_notes[0]["deck"] or plan["deck"], long_notes)
        tmp, sha256, size = spool_bytes(text.encode("utf-8"))
        title = sanitize_filename(f"{plan['deck'].replace('::', ' - ')} (Anki)")[:240] + ".md"
        source = create_source(
            db,
            user=user,
            course_id=course.id,
            tmp=tmp,
            sha256=sha256,
            size=size,
            filename=title,
            kind="markdown",
            mime="text/markdown",
            origin="import",
            request_id=request_id,
        )
        sources.append({"id": str(source.id), "filename": source.filename, "course_id": cid, "notes": len(long_notes)})
    db.flush()
    result = {
        "created": created,
        "updated": updated,
        "duplicates": duplicates,
        "with_history": replayed,
        "sources": sources,
        "skipped": sum(1 for n in notes if n["kind"] == "skip"),
        "left_out": sorted(left),
        "courses": [{"id": str(c.id), "title": c.title, "kind": c.kind} for c in targets.values()],
        "update": update,
    }
    details = {k: v for k, v in result.items() if k not in ("sources", "courses")}
    audit(
        db,
        actor_id=user.id,
        action="anki.imported",
        target_type="anki_import",
        target_id=uuid.UUID(plan["id"]),
        details={**details, "deck": plan["deck"], "sha256": plan["sha256"], "reverse": reverse, "history": history},
        request_id=request_id,
    )
    for c in targets.values():
        learning_event(
            db,
            user_id=user.id,
            entity_type="course",
            entity_id=c.id,
            event_type="facts.imported",
            payload={"deck": plan["deck"], "created": created, "updated": updated, "origin": ORIGIN},
            request_id=request_id,
        )
    return result


def finish(user: User, import_id: uuid.UUID) -> None:
    """After the import committed: the plan is no longer needed."""
    shutil.rmtree(_dir(user.id, import_id), ignore_errors=True)


def discard(db: Session, user: User, import_id: uuid.UUID, request_id: str | None) -> None:
    _read_plan(user.id, import_id)
    finish(user, import_id)
    audit(
        db,
        actor_id=user.id,
        action="anki.discarded",
        target_type="anki_import",
        target_id=import_id,
        details={},
        request_id=request_id,
    )


def expire_all() -> int:
    """Remove plans past their retention (the worker, every 10 minutes); never raises."""
    removed = 0
    now = clock.now()
    try:
        for user_dir in _root().iterdir() if _root().exists() else []:
            for d in user_dir.iterdir():
                try:
                    plan = json.loads((d / "plan.json").read_text(encoding="utf-8"))
                    expired = datetime.fromisoformat(plan["expires_at"]) < now
                except (OSError, ValueError, KeyError):
                    expired = True
                if expired:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1
    except OSError:  # pragma: no cover
        log.exception("could not expire Anki imports")
    return removed
