"""The export's ``data/`` folder: every table that holds something of the learner, for another program (2026-12-20).

One JSON file per table, with the ids, so that records can be put together again, and ``manifest.json`` with the
format's name, what is in it and what was left out and why.

**Nothing is forgotten by accident.** ``PARTS`` and ``LEFT_OUT`` together name every table of the database, and
``HIDDEN`` every column that is left out of an exported table. ``tests/test_export_complete.py`` fails when a new
table is in neither, so whoever adds one decides where it belongs.

**Which rows** are the learner's follows the database's own references, the same way as deleting an account
(services/purge.py): what would go with the account (or with the chosen courses) is what the export holds. Rows that
wait in Recently deleted, and what hangs on them, are left out unless the learner asks for them.
"""

from __future__ import annotations

import json
import uuid
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import IO, Any

from sqlalchemy import ColumnElement, Table, and_, false, func, not_, or_, select
from sqlalchemy.orm import Session

from ..models import Attempt, Base, Course, User
from .purge import Plan, plan

FORMAT = "recallspring-export/1"
CHUNK = 500

MATERIAL, NOTES, ANSWERS, CHATS, ACTIVITY, ACCOUNT = "material", "notes", "answers", "chats", "activity", "account"
ALL_PARTS = (MATERIAL, NOTES, ANSWERS, CHATS, ACTIVITY, ACCOUNT)
ALWAYS = "always"

# table -> the part of the export it belongs to
PARTS: dict[str, str] = {
    "courses": ALWAYS,
    "course_groups": ALWAYS,
    "syllabus_items": ALWAYS,
    "concepts": ALWAYS,
    "source_folders": MATERIAL,
    "sources": MATERIAL,
    "source_sections": MATERIAL,
    "concept_sources": MATERIAL,
    "transcriptions": MATERIAL,
    "audio_positions": MATERIAL,
    "audio_chapter_sets": MATERIAL,
    "notes": NOTES,
    "note_revisions": NOTES,
    "explanations": NOTES,
    "explanation_versions": NOTES,
    "explanation_feedback": NOTES,
    "cheat_sheets": NOTES,
    "cheat_sheet_items": NOTES,
    "study_targets": ANSWERS,
    "study_target_scope": ANSWERS,
    "target_profiles": ANSWERS,
    "study_sessions": ANSWERS,
    "questions": ANSWERS,
    "question_concepts": ANSWERS,
    "quizzes": ANSWERS,
    "quiz_items": ANSWERS,
    "attempts": ANSWERS,
    "assessments": ANSWERS,
    "review_state": ANSWERS,
    "review_deferrals": ANSWERS,
    "review_runs": ANSWERS,
    "review_run_items": ANSWERS,
    "facts": ANSWERS,
    "fact_answers": ANSWERS,
    "ai_chat_folders": CHATS,
    "ai_conversations": CHATS,
    "ai_messages": CHATS,
    "ai_conversation_sources": CHATS,
    "focus_sessions": ACTIVITY,
    "users": ACCOUNT,
    "availability_overrides": ACCOUNT,
    "change_proposals": ACCOUNT,
    "restore_requests": ACCOUNT,
    "suspensions": ACCOUNT,
    "exports": ACCOUNT,
    "passkeys": ACCOUNT,
    "oauth_grants": ACCOUNT,
    "connector_tokens": ACCOUNT,
    "connector_usage": ACCOUNT,
    "drive_connections": ACCOUNT,
    "ai_grading_settings": ACCOUNT,
    "ai_grading_connections": ACCOUNT,
    "ai_grading_models": ACCOUNT,
    "ai_usage_ledger": ACCOUNT,
    "ai_ghost_usage": ACCOUNT,
}

_SECRET = "it only proves who you are to this server; it would let somebody else in"
_SERVER = "it belongs to the whole server, not to your account"
_WORK = "the server's own passing notes about work it did or is doing"
_AGAIN = "worked out again from your answers whenever it is needed"

# table -> why it is not in the export (shown in manifest.json)
LEFT_OUT: dict[str, str] = {
    "learning_events": "in history.csv and data/history.json, in the words History uses",
    "audit_events": "in history.csv and data/history.json, in the words History uses",
    "auth_sessions": _SECRET,
    "sign_in_links": _SECRET,
    "second_steps": _SECRET,
    "recovery_codes": _SECRET,
    "second_step_removals": "the steps of turning off two-step sign-in; what happened is in History",
    "mail_codes": _SECRET,
    "oauth_requests": _SECRET,
    "oauth_tokens": _SECRET,
    "mail_messages": "messages waiting to be sent to you; their text is deleted once they are sent",
    "account_notices": "notices about your account that you see until you close them; what happened is in History",
    "server_message_closes": "which message of the operator you closed",
    "review_shadow": _AGAIN,
    "focus_timers": "where a running Focus timer stands; finished blocks are in focus.csv",
    "transcription_pieces": "the parts of a recording while it is transcribed; the transcript is among your files",
    "drive_items": "which copy is which in your own cloud folder",
    "idempotency_records": "kept for 24 hours so that a repeated request is not done twice",
    "jobs": _WORK,
    "invitations": _SERVER,
    "invitation_requests": _SERVER,
    "open_sign_up": _SERVER,
    "sign_ups": _SERVER,
    "used_checks": _SERVER,
    "server_messages": _SERVER,
    "oauth_clients": _SERVER,
    "oauth_blocked_hosts": _SERVER,
    "transcriber_nodes": _SERVER,
}

# table -> {column: why it is not there}
HIDDEN: dict[str, dict[str, str]] = {
    "users": {"password_hash": _SECRET},
    "suspensions": {"created_by": "the operator's account on this server"},
    "passkeys": dict.fromkeys(("credential_id", "public_key", "sign_count"), _SECRET),
    "connector_tokens": {"token_hash": _SECRET},
    "ai_grading_settings": {"key_hint": "the end of your API key"},
    "ai_grading_connections": {"key_hint": "the end of your API key"},
    "sources": {"storage_key": "where the server keeps the file; the file itself is in the course's material folder"},
    "source_sections": {
        "text": "the text read out of your file; the file itself is in the course's material folder",
        "tsv": "the search index",
    },
}

Step = Callable[[zipfile.ZipFile, dict[str, int]], None]  # writes one file, notes how many records it holds

NO_KEY = "This question has no answer of yours yet, so its answer key is not in the export."


@dataclass(frozen=True)
class Chosen:
    """What the learner asked for. ``course_ids`` None = everything of the account."""

    user_id: uuid.UUID
    parts: frozenset[str]
    course_ids: tuple[uuid.UUID, ...] | None = None
    deleted: bool = False

    @property
    def whole(self) -> bool:
        return self.course_ids is None

    def has(self, part: str) -> bool:
        return part in self.parts


# ---------------------------------------------------------------- which rows


def _deleted_tables() -> Iterator[Table]:
    for table in Base.metadata.sorted_tables:
        if table.name != "users" and "deleted_at" in table.c and "user_id" in table.c:
            yield table


def _waiting(user_id: uuid.UUID) -> dict[str, list[ColumnElement[bool]]]:
    """Per table the conditions for rows in Recently deleted and everything that hangs on them."""
    out: dict[str, list[ColumnElement[bool]]] = {}
    for table in _deleted_tables():
        gone = plan(table, and_(table.c.user_id == user_id, table.c.deleted_at.is_not(None)))
        for name, conditions in gone.where.items():
            out.setdefault(name, []).extend(conditions)
    return out


def _root(chosen: Chosen) -> Plan:
    if chosen.course_ids is None:
        return plan(User.__table__, User.__table__.c.id == chosen.user_id)  # type: ignore[arg-type]
    courses: Table = Course.__table__  # type: ignore[assignment]
    return plan(courses, and_(courses.c.user_id == chosen.user_id, courses.c.id.in_(chosen.course_ids)))


def conditions(chosen: Chosen) -> dict[str, ColumnElement[bool]]:
    """For every exported table the rows that go in."""
    root = _root(chosen)
    waiting = {} if chosen.deleted else _waiting(chosen.user_id)
    out: dict[str, ColumnElement[bool]] = {}
    for name, part in PARTS.items():
        if part != ALWAYS and not chosen.has(part):
            continue
        if not chosen.whole and part == ACCOUNT:
            continue
        if name not in root.where:
            continue
        rows = root.condition(name)
        if name in waiting:  # a reference that is not set is not "waiting"
            rows = and_(rows, not_(func.coalesce(or_(*waiting[name]), false())))
        out[name] = rows
    return out


# ---------------------------------------------------------------- writing


def plain(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"not exportable: {type(value).__name__}")


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=plain)


@contextmanager
def opened(zf: zipfile.ZipFile, path: str, at: datetime) -> Iterator[IO[bytes]]:
    """One file of the ZIP, written a piece at a time."""
    info = zipfile.ZipInfo(path, date_time=at.timetuple()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    with zf.open(info, "w", force_zip64=True) as fh:
        yield fh


def write_list(
    zf: zipfile.ZipFile, path: str, at: datetime, head: dict[str, Any], key: str, rows: Iterator[Any]
) -> int:
    """``{...head, "<key>": [one record per line]}``; the number of records."""
    n = 0
    with opened(zf, path, at) as fh:
        start = _dump(head)[:-1]
        fh.write(f"{start}{', ' if head else ''}{_dump(key)}: [".encode())
        for row in rows:
            fh.write((",\n" if n else "\n").encode() + _dump(row).encode())
            n += 1
        fh.write(b"\n]}\n")
    return n


def _order(table: Table) -> list[Any]:
    first = [table.c[c] for c in ("created_at", "submitted_at", "position", "day") if c in table.c][:1]
    return [*first, *table.primary_key.columns]


def _rows(db: Session, name: str, where: ColumnElement[bool]) -> Iterator[dict[str, Any]]:
    table = Base.metadata.tables[name]
    hidden = HIDDEN.get(name, {})
    columns = [c for c in table.c if c.name not in hidden]
    extra = []
    if name == "questions":  # the key of a question the learner has not answered would give it away
        answered = select(Attempt.id).where(Attempt.question_id == table.c.id, Attempt.user_id == table.c.user_id)
        extra = [answered.exists().label("_answered")]
    stmt = select(*columns, *extra).where(where).order_by(*_order(table))
    for row in db.execute(stmt, execution_options={"yield_per": CHUNK}).mappings():
        record = dict(row)
        if name == "questions" and not record.pop("_answered"):
            record["rubric"] = None
            record["answer_key"] = NO_KEY
        yield record


def steps(db: Session, chosen: Chosen, root: str, now: datetime) -> list[Step]:
    """One step per table; each writes ``data/<table>.json`` and notes how many records it holds."""

    def step(name: str, where: ColumnElement[bool]) -> Step:
        def run(zf: zipfile.ZipFile, counts: dict[str, int]) -> None:
            head = {"format": FORMAT, "table": name}
            counts[name] = write_list(zf, f"{root}/data/{name}.json", now, head, "rows", _rows(db, name, where))

        return run

    return [step(name, where) for name, where in conditions(chosen).items()]


def manifest(chosen: Chosen, now: datetime, version: str, timezone: str, counts: dict[str, int]) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "made_by": f"RecallSpring {version}",
        "exported_at": now.isoformat(),
        "timezone": timezone,
        "parts": [p for p in ALL_PARTS if chosen.has(p)],
        "courses": "all" if chosen.course_ids is None else [str(c) for c in chosen.course_ids],
        "recently_deleted": chosen.deleted,
        "records": counts,
        "left_out": {
            "tables": LEFT_OUT,
            "columns": HIDDEN,
            "answer_keys": "of questions you have not answered yet",
            "recently_deleted": None if chosen.deleted else "not asked for",
        },
    }
