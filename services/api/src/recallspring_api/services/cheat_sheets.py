"""Cheat sheets (2026-11-28): one printable sheet per exam.

Four parts, each switchable in the sheet's options:

* **Key points and formulas** - written by the assistant on the learner's request, from the material. Every line
  cites at least one section of the course; a line without one is refused (and reported back), never stored.
* **From your notes** - written by the assistant too: only what the learner's note has and the material does not
  (a mnemonic, a tip from the lecture). The line names its note; the note itself is never changed.
* **Your mistakes** - deterministic, no model call: the gaps named in the feedback on the learner's latest graded
  answer per concept in the exam's scope (as on the readiness page). Off by default.
* **Review first** - deterministic: the weakest concepts from the exam's readiness, in the same order. Off by default.

The learner can pin a line (always kept when the sheet has to fit), hide it, edit it for this sheet only or remove
it; nothing is deleted for good (``deleted_at``, restorable). When the assistant writes lines for a concept again, its
earlier lines for that concept are replaced, except lines the learner pinned or edited. A new exam's sheet starts
from the course's other sheets, so pinned and edited lines carry over (e.g. from the midterms to the final exam).

Fitting the sheet on N pages happens in the browser, which measures the printed text; the API gives each concept a
``drop_rank`` (0 = left out first: the strongest concepts go first).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock
from ..errors import ApiError, not_found
from ..models import CheatSheet, CheatSheetItem, Concept, Course, Note, Source, SourceSection, StudyTarget, User
from ..schemas import CheatSheetItemPatchIn, CheatSheetOptionsIn, CheatSheetWriteIn
from . import assistants, readiness
from .events import audit
from .targets import scope_concepts

# The strongest concepts are left out first when the sheet has to fit.
STRENGTH = {"solid": 0, "developing": 1, "not_practised": 2, "not_studied": 3, "weak": 4}
MAX_GAPS = 3


def _owned_target(db: Session, user: User, target_id: uuid.UUID) -> tuple[StudyTarget, Course]:
    target = db.get(StudyTarget, target_id)
    if target is None or target.user_id != user.id or target.deleted_at is not None:
        raise not_found("Exam")
    course = db.get(Course, target.course_id)
    if course is None or course.deleted_at is not None or course.user_id != user.id:
        raise not_found("Exam")
    return target, course


def options(sheet: CheatSheet) -> dict[str, Any]:
    try:
        return CheatSheetOptionsIn.model_validate(sheet.options or {}).model_dump()
    except ValueError:  # stored by an older version: fall back to the defaults
        return CheatSheetOptionsIn().model_dump()


def _live_items(db: Session, sheet_id: uuid.UUID) -> list[CheatSheetItem]:
    return list(
        db.scalars(
            select(CheatSheetItem)
            .where(CheatSheetItem.sheet_id == sheet_id, CheatSheetItem.deleted_at.is_(None))
            .order_by(CheatSheetItem.position, CheatSheetItem.created_at)
        )
    )


def get_or_create(db: Session, user: User, target: StudyTarget) -> CheatSheet:
    sheet = db.scalar(select(CheatSheet).where(CheatSheet.user_id == user.id, CheatSheet.target_id == target.id))
    if sheet is not None:
        return sheet
    sheet = CheatSheet(user_id=user.id, target_id=target.id, options=CheatSheetOptionsIn().model_dump())
    db.add(sheet)
    db.flush()
    _carry_over(db, user, target, sheet)
    return sheet


def _carry_over(db: Session, user: User, target: StudyTarget, sheet: CheatSheet) -> None:
    """Start from the course's other sheets: per concept in scope, the lines of the most recent exam that has any."""
    scope = scope_concepts(db, target)
    if not scope:
        return
    others = db.execute(
        select(CheatSheet, StudyTarget)
        .join(StudyTarget, StudyTarget.id == CheatSheet.target_id)
        .where(
            CheatSheet.user_id == user.id,
            CheatSheet.id != sheet.id,
            StudyTarget.course_id == target.course_id,
            StudyTarget.deleted_at.is_(None),
        )
        .order_by(StudyTarget.due_date.desc())
    ).all()
    taken: set[uuid.UUID] = set()
    for other, _ in others:
        found: set[uuid.UUID] = set()
        for item in _live_items(db, other.id):
            if item.concept_id not in scope or item.concept_id in taken:
                continue
            found.add(item.concept_id)
            db.add(
                CheatSheetItem(
                    user_id=user.id,
                    sheet_id=sheet.id,
                    concept_id=item.concept_id,
                    kind=item.kind,
                    text=item.text,
                    formula=item.formula,
                    evidence_refs=list(item.evidence_refs),
                    note_id=item.note_id,
                    note_revision=item.note_revision,
                    provider=item.provider,
                    model=item.model,
                    position=item.position,
                    pinned=item.pinned,
                    hidden=item.hidden,
                    edited_text=item.edited_text,
                    copied_from_id=item.id,
                )
            )
        taken |= found
    db.flush()


# ---------------------------------------------------------------------------------------------------------- views


def _sections(db: Session, user: User, ids: set[str]) -> dict[str, dict[str, Any]]:
    parsed = []
    for ref in ids:
        try:
            parsed.append(uuid.UUID(ref))
        except ValueError:
            continue
    if not parsed:
        return {}
    rows = db.execute(
        select(SourceSection, Source)
        .join(Source, Source.id == SourceSection.source_id)
        .where(SourceSection.id.in_(parsed), SourceSection.user_id == user.id, Source.deleted_at.is_(None))
    ).all()
    return {
        str(section.id): {
            "section_id": str(section.id),
            "source_id": str(source.id),
            "filename": source.filename,
            "page": section.page,
            "label": section.citation_label,
        }
        for section, source in rows
    }


def _notes(db: Session, user: User, ids: set[uuid.UUID]) -> dict[uuid.UUID, Note]:
    if not ids:
        return {}
    return {n.id: n for n in db.scalars(select(Note).where(Note.id.in_(ids), Note.user_id == user.id))}


def item_view(
    item: CheatSheetItem, sections: dict[str, dict[str, Any]], notes: dict[uuid.UUID, Note]
) -> dict[str, Any]:
    note = notes.get(item.note_id) if item.note_id else None
    return {
        "id": str(item.id),
        "concept_id": str(item.concept_id),
        "kind": item.kind,
        "text": item.edited_text if item.edited_text is not None else item.text,
        "original_text": item.text if item.edited_text is not None else None,
        "formula": item.formula,
        "refs": [sections[r] for r in item.evidence_refs if r in sections],
        "note": (
            {
                "id": str(note.id),
                "title": note.title,
                "saved_at": note.saved_at.isoformat(),
                "deleted": note.deleted_at is not None,
                "changed_since": note.revision != item.note_revision,
            }
            if note is not None
            else None
        ),
        "pinned": item.pinned,
        "hidden": item.hidden,
        "edited": item.edited_text is not None,
        "carried_over": item.copied_from_id is not None,
        "provider": item.provider,
        "model": item.model,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def ensure(db: Session, user: User, target_id: uuid.UUID) -> bool:
    """Make the exam's sheet if it has none yet (carrying lines over from the course's other sheets). True when
    it was made, so a read can commit it and the new lines keep their IDs."""
    target, _ = _owned_target(db, user, target_id)
    exists = db.scalar(select(CheatSheet.id).where(CheatSheet.user_id == user.id, CheatSheet.target_id == target.id))
    if exists is not None:
        return False
    get_or_create(db, user, target)
    return True


def view(db: Session, user: User, target_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    target, course = _owned_target(db, user, target_id)
    sheet = get_or_create(db, user, target)
    ready = readiness.readiness(db, user, target_id, now)
    items = _live_items(db, sheet.id)
    sections = _sections(db, user, {r for i in items for r in i.evidence_refs})
    notes = _notes(db, user, {i.note_id for i in items if i.note_id})
    by_concept: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_concept.setdefault(str(item.concept_id), []).append(item_view(item, sections, notes))

    rows = [c for g in ready["groups"] for c in g["concepts"]]
    ranked = sorted(
        rows,
        key=lambda c: (
            STRENGTH.get(c["state"], 2),
            -(c["last_grade"] if isinstance(c["last_grade"], int) else -1),
        ),
    )
    drop_rank = {c["id"]: i for i, c in enumerate(ranked)}
    groups = []
    for g in ready["groups"]:
        groups.append(
            {
                "title": g["title"],
                "pages": g.get("pages"),
                "concepts": [
                    {
                        "id": c["id"],
                        "term": c["term"],
                        "state": c["state"],
                        "drop_rank": drop_rank[c["id"]],
                        "items": by_concept.get(c["id"], []),
                    }
                    for c in g["concepts"]
                ],
            }
        )
    mistakes = [
        {
            "concept_id": c["id"],
            "term": c["term"],
            "attempt_id": c["feedback"]["attempt_id"],
            "grade": c["feedback"]["grade"],
            "gaps": c["feedback"]["gaps"][:MAX_GAPS],
            "answered_at": c["feedback"]["answered_at"],
            "question": c["feedback"]["question"],
        }
        for c in rows
        if c["feedback"]
        and c["feedback"]["gaps"]
        and isinstance(c["feedback"]["grade"], int)
        and c["feedback"]["grade"] <= 3
    ]
    review_first = [{"concept_id": w["id"], "term": w["term"], "reason": w["reason"]} for w in ready["weakest"]]
    written = [i for i in items if not i.hidden]
    covered = {str(i.concept_id) for i in items}
    return {
        "id": str(sheet.id),
        "revision": sheet.revision,
        "updated_at": sheet.updated_at.isoformat() if sheet.updated_at else None,
        "target": ready["target"],
        "options": options(sheet),
        "groups": groups,
        "mistakes": mistakes,
        "review_first": review_first,
        "counts": {
            "concepts": len(rows),
            "points": sum(1 for i in written if i.kind != "note"),
            "notes": sum(1 for i in written if i.kind == "note"),
            "hidden": sum(1 for i in items if i.hidden),
            "mistakes": len(mistakes),
            "without_lines": sum(1 for c in rows if c["id"] not in covered),
        },
        "prompt": f"Make my cheat sheet for {course.title}: {target.name}.",
    }


def compact(full: dict[str, Any]) -> dict[str, Any]:
    """The connector's version: per concept its lines (id, kind, text, pinned/edited) and which concepts have none."""
    concepts = []
    for g in full["groups"]:
        for c in g["concepts"]:
            concepts.append(
                {
                    "concept_id": c["id"],
                    "term": c["term"],
                    "group": g["title"],
                    "lines": [
                        {
                            k: i[k]
                            for k in ("id", "kind", "text", "formula", "pinned", "edited", "hidden")
                            if i[k] not in (None, False)
                        }
                        | {"source": [r["label"] for r in i["refs"]] or ([i["note"]["title"]] if i["note"] else [])}
                        for i in c["items"]
                    ],
                }
            )
    return {
        "target": {k: full["target"][k] for k in ("id", "name", "due_date")},
        "options": full["options"],
        "concepts": concepts,
        "without_lines": [c["term"] for c in concepts if not c["lines"]],
        "note": (
            "Write lines with write_cheat_sheet: per concept the key points and formulas from the material (each with "
            "its section IDs) and, from the learner's notes, only what the material lacks (with the note ID). Lines "
            "the learner pinned or edited are kept; your earlier lines for the same concepts are replaced."
        ),
    }


# --------------------------------------------------------------------------------------------------------- writes


def write(
    db: Session,
    user: User,
    target_id: uuid.UUID,
    payload: CheatSheetWriteIn,
    *,
    client: str | None,
    model: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    target, _ = _owned_target(db, user, target_id)
    sheet = get_or_create(db, user, target)
    scope = scope_concepts(db, target)
    concept_ids = {i.concept_id for i in payload.items}
    live = set(
        db.scalars(
            select(Concept.id).where(
                Concept.id.in_(concept_ids), Concept.user_id == user.id, Concept.deleted_at.is_(None)
            )
        )
    )
    outside = [str(c) for c in concept_ids if c not in live or c not in scope]
    if outside:
        raise ApiError(
            422,
            "concept_not_in_scope",
            "Some concepts are not in this exam's scope. Use the concept IDs from get_cheat_sheet.",
            {"concept_ids": outside},
        )
    ref_ids = []
    for ref in {r for i in payload.items for r in i.evidence_refs}:
        try:
            ref_ids.append(uuid.UUID(ref))
        except ValueError:
            continue
    allowed = (
        {
            str(sid)
            for sid in db.scalars(
                select(SourceSection.id)
                .join(Source, Source.id == SourceSection.source_id)
                .where(
                    SourceSection.id.in_(ref_ids),
                    SourceSection.user_id == user.id,
                    Source.course_id == target.course_id,
                    Source.deleted_at.is_(None),
                )
            )
        }
        if ref_ids
        else set()
    )
    note_ids = {i.note_id for i in payload.items if i.note_id}
    notes = {
        n.id: n for n in _notes(db, user, note_ids).values() if n.course_id == target.course_id and n.deleted_at is None
    }

    accepted: list[tuple[Any, list[str], Note | None]] = []
    rejected: list[dict[str, Any]] = []
    for index, item in enumerate(payload.items):
        if item.kind == "formula" and not item.formula:
            rejected.append({"index": index, "reason": "A formula line needs the formula."})
            continue
        if item.kind == "note":
            note = notes.get(item.note_id) if item.note_id else None
            if note is None:
                rejected.append(
                    {"index": index, "reason": "A line from the learner's notes needs a note ID of this course."}
                )
                continue
            accepted.append((item, [], note))
            continue
        refs = [r for r in dict.fromkeys(item.evidence_refs) if r in allowed]
        if not refs:
            rejected.append(
                {
                    "index": index,
                    "reason": "No section of this course's material supports it; leave it out or cite one.",
                }
            )
            continue
        accepted.append((item, refs, None))
    if not accepted:
        raise ApiError(422, "nothing_saved", "No line could be saved.", {"rejected": rejected})

    now_concepts = {item.concept_id for item, _, _ in accepted}
    replaced = 0
    now = clock.now()
    for old in _live_items(db, sheet.id):
        if old.concept_id in now_concepts and not old.pinned and old.edited_text is None:
            old.deleted_at = now
            replaced += 1
    provider = assistants.provider_for(client)
    position: dict[uuid.UUID, int] = {}
    for item, refs, note in accepted:
        position[item.concept_id] = position.get(item.concept_id, 0) + 1
        db.add(
            CheatSheetItem(
                user_id=user.id,
                sheet_id=sheet.id,
                concept_id=item.concept_id,
                kind=item.kind,
                text=item.text,
                formula=item.formula or None,
                evidence_refs=refs,
                note_id=note.id if note else None,
                note_revision=note.revision if note else None,
                provider=provider,
                model=model,
                position=position[item.concept_id],
            )
        )
    sheet.revision += 1
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="cheat_sheet.written",
        target_type="study_target",
        target_id=target.id,
        details={
            "saved": len(accepted),
            "rejected": len(rejected),
            "replaced": replaced,
            "concepts": len(now_concepts),
            "provider": provider,
            "model": model,
        },
        request_id=request_id,
    )
    return {
        "saved": len(accepted),
        "replaced": replaced,
        "rejected": rejected,
        "revision": sheet.revision,
        "web_path": f"/exams/{target.id}/cheat-sheet",
    }


def set_options(
    db: Session, user: User, target_id: uuid.UUID, payload: CheatSheetOptionsIn, request_id: str | None
) -> CheatSheet:
    target, _ = _owned_target(db, user, target_id)
    sheet = get_or_create(db, user, target)
    sheet.options = payload.model_dump()
    sheet.revision += 1
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="cheat_sheet.options_changed",
        target_type="study_target",
        target_id=target.id,
        details=sheet.options,
        request_id=request_id,
    )
    return sheet


def change_item(
    db: Session, user: User, item_id: uuid.UUID, payload: CheatSheetItemPatchIn, request_id: str | None
) -> dict[str, Any]:
    item = db.get(CheatSheetItem, item_id)
    if item is None or item.user_id != user.id:
        raise not_found("Line")
    sheet = db.get(CheatSheet, item.sheet_id)
    assert sheet is not None
    _owned_target(db, user, sheet.target_id)
    changes: dict[str, Any] = {}
    if payload.removed is not None:
        if payload.removed and item.deleted_at is None:
            item.deleted_at = clock.now()
            changes["removed"] = True
        elif not payload.removed and item.deleted_at is not None:
            item.deleted_at = None
            changes["removed"] = False
    if item.deleted_at is not None and "removed" not in changes:
        raise ApiError(409, "line_removed", "This line was removed. Restore it first.")
    if payload.pinned is not None and payload.pinned != item.pinned:
        item.pinned = payload.pinned
        changes["pinned"] = payload.pinned
    if payload.hidden is not None and payload.hidden != item.hidden:
        item.hidden = payload.hidden
        changes["hidden"] = payload.hidden
    if payload.revert_edit and item.edited_text is not None:
        item.edited_text = None
        changes["edit"] = "reverted"
    elif payload.edited_text is not None:
        text = payload.edited_text.strip()
        if not text:
            raise ApiError(422, "empty_line", "A line cannot be empty. Hide or remove it instead.")
        if text != (item.edited_text or item.text):
            item.edited_text = None if text == item.text else text
            changes["edit"] = "edited"
    if changes:
        sheet.revision += 1
        db.flush()
        audit(
            db,
            actor_id=user.id,
            action="cheat_sheet.line_changed",
            target_type="cheat_sheet_item",
            target_id=item.id,
            details=changes,
            request_id=request_id,
        )
    sections = _sections(db, user, set(item.evidence_refs))
    notes = _notes(db, user, {item.note_id} if item.note_id else set())
    return item_view(item, sections, notes) | {"removed": item.deleted_at is not None}


# ------------------------------------------------------------------------------------------------------- Markdown


def _md_formula(tex: str | None) -> str:
    return f" ${tex}$" if tex else ""


def markdown(full: dict[str, Any]) -> str:
    """The sheet as Markdown, with the learner's options (hidden lines and switched-off parts left out)."""
    t = full["target"]
    inc = full["options"]["include"]
    out = [f"# Cheat sheet · {t['course']['title']} · {t['name']} ({t['due_date']})", ""]
    for g in full["groups"]:
        lines: list[str] = []
        for c in g["concepts"]:
            for i in c["items"]:
                if i["hidden"]:
                    continue
                if i["kind"] == "note" and not inc["notes"]:
                    continue
                if i["kind"] != "note" and not inc["key_points"]:
                    continue
                ref = ""
                if inc["refs"]:
                    if i["refs"]:
                        ref = " (" + "; ".join(f"{r['filename']}, {r['label']}" for r in i["refs"]) + ")"
                    elif i["note"]:
                        ref = f" (your note: {i['note']['title']})"
                lines.append(f"- **{c['term']}**: {i['text']}{_md_formula(i['formula'])}{ref}")
        if lines:
            out += [f"## {g['title']}", "", *lines, ""]
    if inc["mistakes"] and full["mistakes"]:
        out += ["## Your mistakes", ""]
        out += [f"- **{m['term']}**: " + "; ".join(m["gaps"]) for m in full["mistakes"]]
        out.append("")
    if inc["review_first"] and full["review_first"]:
        out += ["## Review first", "", *[f"- {r['term']}" for r in full["review_first"]], ""]
    return "\n".join(out).rstrip() + "\n"
