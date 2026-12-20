"""Making the export's ZIP in the worker (services/exports.py has the requests and what is in it)."""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
import zipfile
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import __version__, clock
from ..db import new_session
from ..ingest.storage import blob_path
from ..learning.grading import GRADE_NAMES
from ..models import Export, User
from . import export_data, export_pages
from .export_data import ACCOUNT, ACTIVITY, ALL_PARTS, ANSWERS, CHATS, MATERIAL, NOTES, Chosen
from .exports import ACTIVE, KEEP_FOR, remove_file, zip_path

log = logging.getLogger("recallspring.export")

STORED_KINDS = {"pdf", "image", "docx", "pptx", "xlsx", "odt", "odp", "ods"}  # already compressed


class Cancelled(Exception):
    pass


def _still_wanted(export_id: uuid.UUID) -> None:
    with new_session() as db:
        state = db.scalar(select(Export.state).where(Export.id == export_id))
    if state != "running":
        raise Cancelled()


def _progress(export_id: uuid.UUID, done: int, total: int) -> None:
    with new_session() as db:
        row = db.get(Export, export_id)
        if row is not None and row.state == "running":
            row.progress = {"done_files": done, "total_files": total}
            db.commit()


def build(export_id: uuid.UUID) -> None:
    """Make the ZIP. Never raises: failures end as state ``failed`` with a short code."""
    with new_session() as db:
        row = db.get(Export, export_id, with_for_update=True)
        if row is None or row.state not in ACTIVE:
            return
        row.state, row.progress, row.error = "running", {}, None
        db.commit()
    try:
        _build(export_id)
        _deliver(export_id)
    except Cancelled:
        with new_session() as db:
            row = db.get(Export, export_id)
            if row is not None:
                remove_file(row)
        log.info("export %s stopped", export_id)
    except Exception as exc:  # noqa: BLE001 - any failure is reported to the learner as one line
        code = "not_enough_space" if isinstance(exc, OSError) and exc.errno == 28 else "export_failed"
        log.exception("export %s failed", export_id)
        with new_session() as db:
            row = db.get(Export, export_id)
            if row is not None and row.state == "running":
                remove_file(row)
                row.state, row.error, row.finished_at = "failed", code, clock.now()
                db.commit()


def _deliver(export_id: uuid.UUID) -> None:
    """For destination ``drive``: upload the finished ZIP to My Drive › RecallSpring › Exports and delete it here.
    When Drive fails the ZIP stays here to download, with the reason (``drive_<code>``)."""
    from . import my_drive

    with new_session() as db:
        row = db.get(Export, export_id)
        if row is None or row.state != "ready" or row.destination != "drive":
            return
    code = my_drive.send_export(export_id)
    with new_session() as db:
        row = db.get(Export, export_id, with_for_update=True)
        if row is None or row.state != "ready":
            return
        if code is None:
            remove_file(row)
            row.state, row.expires_at, row.error = "expired", clock.now(), None
        else:
            row.error = f"drive_{code}"
        db.commit()


def _chosen(row: Export) -> Chosen:
    o = row.options
    ids = tuple(uuid.UUID(x) for x in o["course_ids"]) if o.get("course_ids") is not None else None
    return Chosen(row.user_id, frozenset(p for p in ALL_PARTS if o.get(p)), ids, bool(o.get("deleted")))


Step = Callable[[zipfile.ZipFile], None]


class _Counts:
    """What went in, for the page and the README."""

    def __init__(self) -> None:
        self.files = self.notes = self.cheat_sheets = self.answers = 0
        self.chats = self.simulations = self.facts = self.history = 0
        self.missing: list[str] = []

    def view(self) -> dict[str, int]:
        return {k: v for k, v in vars(self).items() if isinstance(v, int)} | {"missing_files": len(self.missing)}


def _pages(db: Session, user: User, chosen: Chosen, area: export_pages.Area, n: _Counts) -> list[Step]:
    """The pages for people of one area, one step per file or per small batch."""
    p = export_pages
    out: list[Step] = []
    add = out.append
    if chosen.has(NOTES):

        def notes(ids: list[uuid.UUID]) -> Step:
            def run(zf: zipfile.ZipFile) -> None:
                p.write_notes(zf, db, area, ids)
                n.notes += len(ids)

            return run

        def sheet(target_id: uuid.UUID) -> Step:
            def run(zf: zipfile.ZipFile) -> None:
                p.write_cheat_sheet(zf, db, area, user, target_id)
                n.cheat_sheets += 1

            return run

        every = p.note_ids(db, area)
        for start in range(0, len(every), 50):
            add(notes(every[start : start + 50]))
        for target_id in p.sheet_ids(db, area):
            add(sheet(target_id))
        for cid in area.courses:
            add(lambda zf, cid=cid: _ignore(p.write_explanations(zf, db, area, cid)))  # type: ignore[misc]
    for cid in area.courses:
        add(lambda zf, cid=cid: _ignore(p.write_concepts(zf, db, area, cid)))  # type: ignore[misc]
    if chosen.has(ANSWERS):

        def course(cid: uuid.UUID) -> Step:
            def run(zf: zipfile.ZipFile) -> None:
                p.write_exams(zf, db, area, cid)
                n.facts += p.write_facts(zf, db, area, cid)
                if cid in full:
                    n.answers += p.write_answers(zf, db, area, cid)
                    p.write_study_sessions(zf, db, area, cid)

            return run

        def quiz(quiz_id: uuid.UUID) -> Step:
            def run(zf: zipfile.ZipFile) -> None:
                p.write_quiz(zf, db, area, quiz_id)
                n.simulations += 1

            return run

        full = set(area.full_courses)
        for cid in area.courses:
            add(course(cid))
        for quiz_id in p.quiz_ids(db, area):
            add(quiz(quiz_id))
    if chosen.has(CHATS):
        folders = p.chat_folders(db, area)

        def chat(cid: uuid.UUID) -> Step:
            def run(zf: zipfile.ZipFile) -> None:
                p.write_chat(zf, db, area, folders, cid)
                n.chats += 1

            return run

        for cid in p.chat_ids(db, area):
            add(chat(cid))
    if chosen.has(ACTIVITY):
        add(lambda zf: _ignore(p.write_focus(zf, db, area)))
    return out


def _ignore(_: object) -> None:
    return None


def _answers_json(db: Session, user: User, all_areas: list[export_pages.Area], root: str, now: datetime) -> Step:
    def run(zf: zipfile.ZipFile) -> None:
        head = {
            "exported_at": now.isoformat(),
            "timezone": user.timezone,
            "note": "Grades are judgements of single answers, not validated test scores.",
            "grade_names": GRADE_NAMES,
        }
        rows = (full for area in all_areas for _, full in export_pages.answers(db, area, area.full_courses))
        export_data.write_list(zf, f"{root}/answers.json", now, head, "answers", rows)

    return run


def _history_json(db: Session, user: User, root: str, now: datetime) -> Step:
    def run(zf: zipfile.ZipFile) -> None:
        from .overview import whole_history

        head = {"format": export_data.FORMAT, "table": "history"}
        export_data.write_list(zf, f"{root}/data/history.json", now, head, "rows", whole_history(db, user))

    return run


def _readme(user: User, chosen: Chosen, now: datetime, n: _Counts) -> str:
    lines = []
    if chosen.has(MATERIAL):
        lines.append("  <course>/material/        your files as you uploaded them, in your own folders")
    if chosen.has(NOTES):
        lines += [
            "  <course>/notes/           your notes as Markdown (.md), exactly as saved; named by date and title",
            "                            (earlier versions in a folder of their own)",
            "  <course>/cheat sheets/    each exam's cheat sheet, with your choices on its page",
            "  <course>/explanations.md  your own explanations of concepts and the feedback on them",
        ]
    lines.append("  <course>/concepts.csv     concepts with their topic, whether you studied them, and the next review")
    if chosen.has(ANSWERS):
        lines += [
            "  <course>/exams.csv        your exams and midterms, what they cover and how they went",
            "  <course>/simulations/     each simulation: questions, your answers, points and feedback",
            "  <course>/answers.csv      one row per answer with the grade in force (opens in a spreadsheet)",
            "  <course>/facts.csv        facts to learn by heart, with their state and next review;",
            "                            fact answers.csv has every answer to them",
            "  <course>/study sessions.csv  sessions with an assistant, with their summaries",
            "  answers.json              every answer with its question, sources and every assessment",
        ]
    if chosen.has(CHATS):
        lines.append("  chats/                    your conversations in Chat, in your own folders")
    if chosen.has(ACTIVITY):
        lines.append("  focus.csv                 your Focus blocks")
        if chosen.whole:
            lines.append("  history.csv               what happened in your account, as History says it, and sign-ins")
    if chosen.has(ACCOUNT) and chosen.whole:
        lines.append("  account/                  your settings, connected assistants and what grading cost")
    if chosen.deleted:
        lines.append(f"  {export_pages.DELETED}/         the same for what waits in Recently deleted")
    lines.append(f"  data/                     the same records for another program ({export_data.FORMAT})")
    absent = [
        "Passwords, passkeys' keys, API keys, sign-in tokens, two-step sign-in codes.",
        "The answer key of questions you have not answered yet.",
        "The server's own records and anything of another learner's. data/manifest.json lists every table and why.",
    ]
    if not chosen.deleted:
        absent.insert(0, "What waits in Recently deleted. Restore it first, or choose it when you make the export.")
    if not chosen.whole:
        absent.insert(0, "Your other courses, History and your account: you chose only some courses.")
    left = [p for p in ALL_PARTS if not chosen.has(p)]
    if left:
        names = {ACTIVITY: "Focus and History", ANSWERS: "answers and exams"}
        absent.insert(0, f"Not chosen: {', '.join(names.get(x, x) for x in left)}.")
    text = (
        f"RecallSpring export\n"
        f"Made {now:%Y-%m-%d %H:%M} ({user.timezone}) for {user.username}.\n\n"
        "What is in here (a file is there only when there is something to put in it):\n"
        + "\n".join(lines)
        + "\n\nWhat is not in here:\n"
        + "\n".join(f"  - {x}" for x in absent)
        + "\n\n"
        "Times are in your time zone; in data/ they carry their own. Grades: 0 No evidence, 1 Fragile, 2 Partial,\n"
        "3 Solid, 4 Transfer. A grade is an AI (or your own) judgement of one answer against the course material. It\n"
        "is not a validated test score. 'provisional' marks grades given without enough evidence; 'overridden' marks\n"
        "grades you changed (answers.json keeps the original too).\n\n"
        "This export is not encrypted. Keep it where only you can open it.\n"
    )
    if n.missing:
        text += (
            "\nThese files could not be found on the server and are NOT in this export. Tell the operator:\n"
            + "\n".join(f"  - {x}" for x in n.missing)
            + "\n"
        )
    return text


def _build(export_id: uuid.UUID) -> None:
    n = _Counts()
    with new_session() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})  # one moment for every file
        row = db.get(Export, export_id)
        assert row is not None
        user = db.get(User, row.user_id)
        assert user is not None
        now = clock.now().astimezone(ZoneInfo(user.timezone))
        chosen = _chosen(row)
        target = zip_path(row)
        root = f"RecallSpring export {now:%Y-%m-%d}"
        all_areas = export_pages.areas(db, user, chosen, root, now)
        files = [f for area in all_areas for f in export_pages.file_rows(db, area)] if chosen.has(MATERIAL) else []
        steps: list[Step] = [s for area in all_areas for s in _pages(db, user, chosen, area, n)]
        if chosen.has(ANSWERS):
            steps.append(_answers_json(db, user, all_areas, root, now))
        if chosen.has(ACTIVITY) and chosen.whole:
            steps.append(lambda zf: setattr(n, "history", export_pages.write_history(zf, db, all_areas[0], user)))
            steps.append(_history_json(db, user, root, now))
        if chosen.has(ACCOUNT) and chosen.whole:
            steps.append(lambda zf: export_pages.write_account(zf, db, all_areas[0], user))
        records: dict[str, int] = {}
        for write in export_data.steps(db, chosen, root, now):
            steps.append(lambda zf, write=write: write(zf, records))  # type: ignore[misc]
        total = len(steps) + len(files) + 1
        done, last_tick = 0, time.monotonic()

        def tick() -> None:
            nonlocal done, last_tick
            done += 1
            if time.monotonic() - last_tick > 1.0 or done == total:
                _still_wanted(export_id)
                _progress(export_id, done, total)
                last_tick = time.monotonic()

        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(".part")
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for step in steps:
                step(zf)
                tick()
            db.expunge(user)
            db.rollback()  # nothing is read from here on; large files may take a while
            for _, key, kind, path in files:
                source = blob_path(key)
                if source.exists():
                    method = zipfile.ZIP_STORED if kind in STORED_KINDS else zipfile.ZIP_DEFLATED
                    zf.write(source, path, compress_type=method)
                    n.files += 1
                else:
                    log.error("export %s: a stored file is missing", export_id)
                    n.missing.append(path.removeprefix(f"{root}/"))
                tick()
            about = export_data.manifest(chosen, now, __version__, user.timezone, records)
            about["missing_files"] = n.missing
            zf.writestr(f"{root}/data/manifest.json", json.dumps(about, ensure_ascii=False, indent=2))
            zf.writestr(f"{root}/README.txt", _readme(user, chosen, now, n))
            tick()
    _still_wanted(export_id)
    os.replace(part, target)
    size = target.stat().st_size
    with new_session() as db:
        row = db.get(Export, export_id, with_for_update=True)
        assert row is not None
        if row.state != "running":
            remove_file(row)
            return
        finished = clock.now()
        row.state, row.finished_at, row.expires_at = "ready", finished, finished + KEEP_FOR
        row.byte_size, row.counts = size, n.view()
        row.progress = {"done_files": total, "total_files": total}
        db.commit()
    log.info("export %s ready: %s bytes", export_id, size)
