"""The export's pages for people: Markdown to read and CSV for a spreadsheet (2026-12-20; services/exports.py puts the
ZIP together, services/export_data.py writes the same records for programs).

An ``Area`` is what one pass over the records covers: the courses as they are, or what waits in Recently deleted
(whole deleted courses, and single deleted items of the courses that stay), which goes into a folder of its own.
Everything is read a piece at a time, so that a long chat or thousands of answers never sit in memory together.
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..learning.grading import GRADE_NAMES
from ..models import (
    AiChatFolder,
    AiConversation,
    AiGradingConnection,
    AiGradingSettings,
    AiUsageLedger,
    Assessment,
    Attempt,
    AvailabilityOverride,
    CheatSheet,
    CheatSheetItem,
    Concept,
    ConnectorToken,
    Course,
    CourseGroup,
    DriveConnection,
    Explanation,
    ExplanationFeedback,
    ExplanationVersion,
    Fact,
    FactAnswer,
    FocusSession,
    Note,
    NoteRevision,
    OAuthGrant,
    Passkey,
    Question,
    QuestionConcept,
    Quiz,
    ReviewState,
    Source,
    SourceFolder,
    StudySession,
    StudyTarget,
    StudyTargetScope,
    SyllabusItem,
    User,
)
from . import ai_conversations, assistants, cheat_sheets, quizzes, shadow
from .calendar import KIND
from .export_data import CHUNK, Chosen, opened
from .file_names import Names, safe_name
from .learning import effective_status
from .reviews import effective_assessment

BLOOM = {1: "Remember", 2: "Understand", 3: "Apply", 4: "Analyze", 5: "Evaluate", 6: "Create"}
DELETED = "Recently deleted"
# Names at the top of the ZIP that a course of the same name must not take.
TOP = ("README.txt", "answers.json", "chats", "account", "data", "focus.csv", "history.csv", DELETED)


# ---------------------------------------------------------------- what one pass covers


@dataclass
class Area:
    """``live``: the courses that stay and their records; otherwise what waits in Recently deleted."""

    user_id: uuid.UUID
    root: str  # folder in the ZIP
    zone: ZoneInfo
    now: datetime
    live: bool
    whole: bool  # everything of the account, also what belongs to no course
    courses: dict[uuid.UUID, str]  # every course of the pass -> title
    gone: set[uuid.UUID]  # of them, the deleted courses
    names: Names
    files: dict[uuid.UUID, str] = field(default_factory=dict)  # a file's id -> its path in the ZIP
    folders: dict[uuid.UUID, str] = field(default_factory=dict)

    def folder(self, course_id: uuid.UUID) -> str:
        """The course's folder; taken when something is written into it, so that no folder stays empty."""
        if course_id not in self.folders:
            self.folders[course_id] = self.names.take(self.root, safe_name(self.courses[course_id], "course"))
        return self.folders[course_id]

    @property
    def full_courses(self) -> list[uuid.UUID]:
        """Courses whose answers, concepts and simulations belong to this pass."""
        return [c for c in self.courses if self.live or c in self.gone]

    def mine(self, model: Any, course: uuid.UUID | None = None) -> ColumnElement[bool]:
        """Records with a ``deleted_at`` of their own."""
        ids = [course] if course else list(self.courses)
        in_course: ColumnElement[bool] = model.course_id.in_(ids)
        if self.whole and course is None and model.course_id.nullable:
            in_course = or_(in_course, model.course_id.is_(None))
        if self.live:
            state: ColumnElement[bool] = model.deleted_at.is_(None)
        else:
            state = or_(model.deleted_at.is_not(None), model.course_id.in_(self.gone))
        return and_(model.user_id == self.user_id, in_course, state)

    def at(self, moment: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
        return moment.astimezone(self.zone).strftime(fmt) if moment else ""

    def dated(self, moment: datetime, title: str | None, fallback: str) -> str:
        return f"{self.at(moment, '%Y-%m-%d')} {safe_name(title, fallback, 100)}"


def areas(db: Session, user: User, chosen: Chosen, root: str, now: datetime) -> list[Area]:
    names = Names()
    for name in TOP:
        names.take(root, name)
    query = select(Course).where(Course.user_id == user.id)
    if chosen.course_ids is not None:
        query = query.where(Course.id.in_(chosen.course_ids), Course.deleted_at.is_(None))
    rows = list(db.scalars(query.order_by(Course.title, Course.id)))
    live = {c.id: c.title for c in rows if c.deleted_at is None}
    zone = ZoneInfo(user.timezone)
    out = [Area(user.id, root, zone, now, True, chosen.whole, live, set(), names)]
    if chosen.deleted:
        every = {c.id: c.title for c in rows}
        out.append(
            Area(user.id, f"{root}/{DELETED}", zone, now, False, chosen.whole, every, set(every) - set(live), names)
        )
    return out


# ---------------------------------------------------------------- writing


def put(zf: zipfile.ZipFile, area: Area, path: str, text: str) -> None:
    with opened(zf, path, area.now) as fh:
        fh.write(text.encode("utf-8"))


def put_csv(zf: zipfile.ZipFile, area: Area, path: str, columns: list[str], rows: Iterable[dict[str, Any]]) -> int:
    """A CSV written row by row; the number of rows."""
    n = 0
    with opened(zf, path, area.now) as fh:
        out = io.TextIOWrapper(fh, encoding="utf-8-sig", newline="", write_through=True)  # the BOM: accented letters
        writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\r\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            n += 1
        out.flush()
        out.detach()
    return n


def _chunks[T](items: list[T]) -> Iterator[list[T]]:
    for i in range(0, len(items), CHUNK):
        yield items[i : i + CHUNK]


def _ids(db: Session, stmt: Any) -> list[uuid.UUID]:
    return list(db.scalars(stmt))


def _item_text(item: Any) -> str:
    """One entry of a saved list: usually a sentence, sometimes a record."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("text", "point", "statement", "gap", "strength"):
            if isinstance(item.get(key), str):
                return str(item[key])
    return json.dumps(item, ensure_ascii=False, default=str)


def _quoted(text: str) -> str:
    """The learner's own or an assistant's words, set off so that their headings do not mix with the page's."""
    return "\n".join(f"> {line}" if line else ">" for line in text.splitlines()) or ">"


def _md(text: str | None) -> str:
    """One line for a heading."""
    return re.sub(r"\s+", " ", text or "").strip()


# ---------------------------------------------------------------- material


def file_rows(db: Session, area: Area) -> list[tuple[uuid.UUID, str, str, str]]:
    """(id, storage key, kind, path in the ZIP) for every file of the pass; also fills ``area.files``."""
    folders = {f.id: f for f in db.scalars(select(SourceFolder).where(SourceFolder.user_id == area.user_id))}

    def chain(folder_id: uuid.UUID | None) -> list[str]:
        out: list[str] = []
        seen: set[uuid.UUID] = set()
        while folder_id in folders and folder_id not in seen:
            assert folder_id is not None
            seen.add(folder_id)
            row = folders[folder_id]
            if row.deleted_at is None or not area.live:
                out.append(safe_name(row.name, "folder"))
            folder_id = row.parent_id
        return list(reversed(out))

    out = []
    for s in db.scalars(select(Source).where(area.mine(Source)).order_by(Source.uploaded_at, Source.id)):
        where = "/".join([area.folder(s.course_id), "material", *chain(s.folder_id)])
        path = area.names.take(where, safe_name(s.filename, "document", 160))
        area.files[s.id] = path
        out.append((s.id, s.storage_key, s.kind, path))
    return out


def _photos(area: Area, ids: list[Any] | None) -> str:
    return " | ".join(area.files.get(uuid.UUID(str(i)), "a photo that is not in this export") for i in ids or [])


# ---------------------------------------------------------------- notes, cheat sheets, explanations


def note_ids(db: Session, area: Area) -> list[uuid.UUID]:
    return _ids(db, select(Note.id).where(area.mine(Note)).order_by(Note.saved_at, Note.id))


def write_notes(zf: zipfile.ZipFile, db: Session, area: Area, ids: list[uuid.UUID]) -> None:
    for n in db.scalars(select(Note).where(Note.id.in_(ids)).order_by(Note.saved_at, Note.id)):
        folder = f"{area.folder(n.course_id)}/notes"
        put(zf, area, area.names.take(folder, f"{area.dated(n.saved_at, n.title, 'note')}.md"), n.body)
        earlier = select(NoteRevision).where(NoteRevision.note_id == n.id).order_by(NoteRevision.saved_at)
        for r in db.scalars(earlier):
            if r.kind != "conflict" and (r.title, r.body) == (n.title, n.body):
                continue  # the note as it is now
            label = f"{area.at(r.saved_at, '%Y-%m-%d %H-%M')} {safe_name(r.title, 'note', 100)}"
            if r.kind == "conflict":
                label += " (not saved over a newer one)"
            put(zf, area, area.names.take(f"{folder}/earlier versions", f"{label}.md"), r.body)


def sheet_ids(db: Session, area: Area) -> list[uuid.UUID]:
    has_lines = (
        select(CheatSheetItem.id)
        .join(CheatSheet, CheatSheet.id == CheatSheetItem.sheet_id)
        .where(CheatSheet.target_id == StudyTarget.id, CheatSheetItem.deleted_at.is_(None))
    )
    return _ids(
        db, select(StudyTarget.id).where(area.mine(StudyTarget), has_lines.exists()).order_by(StudyTarget.due_date)
    )


def write_cheat_sheet(zf: zipfile.ZipFile, db: Session, area: Area, user: User, target_id: uuid.UUID) -> None:
    target = db.get(StudyTarget, target_id)
    assert target is not None
    try:
        text = cheat_sheets.markdown(cheat_sheets.view(db, user, target_id, area.now))
    except ApiError:  # its page is closed for a deleted exam: the lines themselves
        lines = db.scalars(
            select(CheatSheetItem)
            .join(CheatSheet, CheatSheet.id == CheatSheetItem.sheet_id)
            .where(CheatSheet.target_id == target_id, CheatSheetItem.deleted_at.is_(None))
            .order_by(CheatSheetItem.position, CheatSheetItem.id)
        )
        text = f"# {_md(target.name)}\n\n" + "\n".join(f"- {_md(i.edited_text or i.text)}" for i in lines) + "\n"
    folder = f"{area.folder(target.course_id)}/cheat sheets"
    put(zf, area, area.names.take(folder, f"{safe_name(target.name, 'exam', 100)}.md"), text)


def write_explanations(zf: zipfile.ZipFile, db: Session, area: Area, course_id: uuid.UUID) -> int:
    """``explanations.md``: the learner's explanations of each concept, every version with the feedback on it."""
    rows = list(
        db.execute(
            select(Explanation.id, Concept.term)
            .join(Concept, Concept.id == Explanation.concept_id)
            .where(Concept.course_id == course_id, Explanation.user_id == area.user_id)
            .where(*([Concept.deleted_at.is_(None)] if area.live else []))
            .order_by(Concept.term, Explanation.id)
        )
    )
    parts: list[str] = []
    for explanation_id, term in rows:
        versions = select(ExplanationVersion).where(ExplanationVersion.explanation_id == explanation_id)
        if area.live:
            versions = versions.where(ExplanationVersion.deleted_at.is_(None))
        elif course_id not in area.gone:
            versions = versions.where(ExplanationVersion.deleted_at.is_not(None))
        block = []
        for v in db.scalars(versions.order_by(ExplanationVersion.number)):
            block.append(f"### Version {v.number}, {area.at(v.created_at)}\n\n{_quoted(v.text)}\n")
            for f in db.scalars(
                select(ExplanationFeedback)
                .where(ExplanationFeedback.version_id == v.id)
                .order_by(ExplanationFeedback.created_at)
            ):
                who = assistants.grader("ai", f.provider, f.model)
                block.append(f"Feedback by {who['name'] if who else 'an assistant'}, {area.at(f.created_at)}:\n")
                for label, items in (("Correct", f.correct), ("Missing", f.missing), ("Wrong", f.wrong)):
                    block.extend(f"- {label}: {_item_text(i)}" for i in items)
                block.append(f"\n{_quoted(f.feedback)}\n")
        if block:
            parts.append(f"## {_md(term)}\n\n" + "\n".join(block))
    if parts:
        head = f"# Your explanations: {_md(area.courses[course_id])}\n\n"
        put(zf, area, f"{area.folder(course_id)}/explanations.md", head + "\n".join(parts))
    return len(parts)


# ---------------------------------------------------------------- concepts and exams


CONCEPT_COLUMNS = [
    "concept",
    "topic",
    "explanation",
    "studied",
    "studied_at",
    "last_review",
    "next_review",
    "graded_answers",
    "times_forgotten",
]


def write_concepts(zf: zipfile.ZipFile, db: Session, area: Area, course_id: uuid.UUID) -> int:
    topics = {t.id: t for t in db.scalars(select(SyllabusItem).where(SyllabusItem.course_id == course_id))}

    def topic(item_id: uuid.UUID | None) -> str:
        out: list[str] = []
        seen: set[uuid.UUID] = set()
        while item_id in topics and item_id not in seen:
            assert item_id is not None
            seen.add(item_id)
            out.append(topics[item_id].title)
            item_id = topics[item_id].parent_id
        return " / ".join(reversed(out))

    def rows() -> Iterator[dict[str, Any]]:
        stmt = (
            select(Concept, ReviewState)
            .outerjoin(ReviewState, and_(ReviewState.concept_id == Concept.id, ReviewState.user_id == area.user_id))
            .where(area.mine(Concept, course_id))
            .order_by(Concept.term, Concept.id)
        )
        for c, r in db.execute(stmt, execution_options={"yield_per": CHUNK}):
            yield {
                "concept": c.term,
                "topic": topic(c.syllabus_item_id),
                "explanation": c.definition_draft or "",
                "studied": effective_status(c, bool(r and r.evidence_count)).replace("_", " "),
                "studied_at": area.at(c.studied_at),
                "last_review": area.at(r.last_review_at) if r else "",
                "next_review": area.at(r.due_at, "%Y-%m-%d") if r else "",
                "graded_answers": r.evidence_count if r else 0,
                "times_forgotten": r.lapse_count if r else 0,
            }

    if db.scalar(select(Concept.id).where(area.mine(Concept, course_id)).limit(1)) is None:
        return 0
    return put_csv(zf, area, f"{area.folder(course_id)}/concepts.csv", CONCEPT_COLUMNS, rows())


GOAL = {"long_term": "remember it long-term", "exam_only": "only for this exam"}
EXAM_COLUMNS = ["exam", "kind", "date", "status", "goal", "result", "scope", "scope_in_detail", "notes"]


def _scope(db: Session, target: StudyTarget) -> str:
    out = []
    for row in db.scalars(select(StudyTargetScope).where(StudyTargetScope.target_id == target.id)):
        source = db.get(Source, row.source_id) if row.source_id else None
        if source is not None:
            pages = f" pages {row.page_from}-{row.page_to}" if row.kind == "pages" else ""
            out.append(f"{source.filename}{pages}")
        if row.syllabus_item_id and (item := db.get(SyllabusItem, row.syllabus_item_id)):
            out.append(item.title)
        if row.concept_id and (concept := db.get(Concept, row.concept_id)):
            out.append(concept.term)
    return " | ".join(out) or "the whole course"


def write_exams(zf: zipfile.ZipFile, db: Session, area: Area, course_id: uuid.UUID) -> int:
    targets = list(
        db.scalars(select(StudyTarget).where(area.mine(StudyTarget, course_id)).order_by(StudyTarget.due_date))
    )
    if not targets:
        return 0
    rows = (
        {
            "exam": t.name,
            "kind": KIND.get(t.kind, t.kind),
            "date": t.due_date.isoformat(),
            "status": t.status,
            "goal": GOAL.get(t.goal, t.goal),
            "result": t.result or "",
            "scope": t.scope_description,
            "scope_in_detail": _scope(db, t),
            "notes": t.notes or "",
        }
        for t in targets
    )
    return put_csv(zf, area, f"{area.folder(course_id)}/exams.csv", EXAM_COLUMNS, rows)


# ---------------------------------------------------------------- answers


ANSWER_COLUMNS = [
    "answered_at",
    "course",
    "concept",
    "question",
    "bloom_level",
    "answer_kind",
    "your_answer",
    "grade",
    "grade_label",
    "provisional",
    "graded_by",
    "explanation",
    "overridden",
    # since 2026-12-20, at the end so that a sheet made for the columns above keeps working
    "simulation",
    "unsure",
    "your_note",
    "photos",
    "replaced",
]


def _answer(
    area: Area,
    attempt: Attempt,
    question: Question,
    quiz: str | None,
    assessments: list[Assessment],
    terms: list[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One answer as a CSV row and as a record of ``answers.json``."""
    eff = effective_assessment(assessments)
    who = assistants.grader(eff.evaluator_kind, eff.provider, eff.model) if eff else None
    overridden = bool(eff and eff.evaluator_kind == "human" and eff.supersedes_id)
    course = area.courses[question.course_id]
    row = {
        "answered_at": area.at(attempt.submitted_at),
        "course": course,
        "concept": "; ".join(terms),
        "question": question.prompt,
        "bloom_level": f"{question.bloom_level} {BLOOM.get(question.bloom_level, '')}".strip(),
        "answer_kind": attempt.kind,
        "your_answer": attempt.answer_text,
        "grade": "" if eff is None or eff.grade is None else eff.grade,
        "grade_label": GRADE_NAMES.get(eff.grade, "") if eff and eff.grade is not None else "Ungraded",
        "provisional": "yes" if eff and eff.status == "provisional" else "no",
        "graded_by": who["name"] if who else "",
        "explanation": eff.feedback if eff else "",
        "overridden": "yes" if overridden else "no",
        "simulation": quiz or "",
        "unsure": "yes" if attempt.guessing else "no",
        "your_note": attempt.learner_note or "",
        "photos": _photos(area, attempt.photo_ids),
        "replaced": "yes" if attempt.replaced_by_id else "no",
    }
    full = {
        "id": str(attempt.id),
        "course": course,
        "concepts": terms,
        "question": {
            "id": str(question.id),
            "prompt": question.prompt,
            "bloom_level": question.bloom_level,
            "type": question.question_type,
            "options": question.options,
            "sources": question.source_refs,
        },
        "answer": {
            "text": attempt.answer_text,
            "kind": attempt.kind,
            "selected_option": attempt.selected_option,
            "selected_options": attempt.selected_options,
            "unsure": attempt.guessing,
            "answered_at": attempt.submitted_at.isoformat(),
            "mode": attempt.answer_mode,
            "captured_via": attempt.captured_via,
            "note": attempt.learner_note,
            "photos": [area.files.get(uuid.UUID(str(i))) for i in attempt.photo_ids or []],
            "simulation": quiz,
            "replaced_by": str(attempt.replaced_by_id) if attempt.replaced_by_id else None,
        },
        "grade_in_force": (
            {
                "grade": eff.grade,
                "label": GRADE_NAMES.get(eff.grade) if eff.grade is not None else "Ungraded",
                "status": eff.status,
                "graded_by": who,
                "overridden": overridden,
            }
            if eff
            else None
        ),
        "assessments": [
            {
                "graded_by": assistants.grader(a.evaluator_kind, a.provider, a.model),
                "status": a.status,
                "grade": a.grade,
                "confidence": a.confidence,
                "explanation": a.feedback,
                "strengths": a.strengths,
                "gaps": a.gaps,
                "evidence": a.evidence_refs,
                "at": a.created_at.isoformat(),
                "replaces_earlier": bool(a.supersedes_id),
            }
            for a in assessments
        ],
    }
    return row, full


def answers(db: Session, area: Area, course_ids: list[uuid.UUID]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    ids = _ids(
        db,
        select(Attempt.id)
        .join(Question, Question.id == Attempt.question_id)
        .where(Attempt.user_id == area.user_id, Question.course_id.in_(course_ids))
        .order_by(Attempt.submitted_at, Attempt.id),
    )
    for some in _chunks(ids):
        pairs = db.execute(
            select(Attempt, Question, Quiz.title)
            .join(Question, Question.id == Attempt.question_id)
            .outerjoin(Quiz, Quiz.id == Attempt.quiz_id)
            .where(Attempt.id.in_(some))
            .order_by(Attempt.submitted_at, Attempt.id)
        ).all()
        by_attempt: dict[uuid.UUID, list[Assessment]] = {}
        for a in db.scalars(select(Assessment).where(Assessment.attempt_id.in_(some)).order_by(Assessment.created_at)):
            by_attempt.setdefault(a.attempt_id, []).append(a)
        terms: dict[uuid.UUID, list[str]] = {}
        for qid, term in db.execute(
            select(QuestionConcept.question_id, Concept.term)
            .join(Concept, Concept.id == QuestionConcept.concept_id)
            .where(QuestionConcept.question_id.in_({q.id for _, q, _ in pairs}))
            .order_by(Concept.term)
        ):
            terms.setdefault(qid, []).append(term)
        for attempt, question, quiz in pairs:
            yield _answer(area, attempt, question, quiz, by_attempt.get(attempt.id, []), terms.get(question.id, []))


def write_answers(zf: zipfile.ZipFile, db: Session, area: Area, course_id: uuid.UUID) -> int:
    rows = (row for row, _ in answers(db, area, [course_id]))
    first = next(rows, None)
    if first is None:
        return 0

    def all_rows() -> Iterator[dict[str, Any]]:
        yield first
        yield from rows

    return put_csv(zf, area, f"{area.folder(course_id)}/answers.csv", ANSWER_COLUMNS, all_rows())


# ---------------------------------------------------------------- simulations


def quiz_ids(db: Session, area: Area) -> list[uuid.UUID]:
    return _ids(
        db,
        select(Quiz.id)
        .where(Quiz.user_id == area.user_id, Quiz.course_id.in_(area.full_courses))
        .order_by(Quiz.created_at, Quiz.id),
    )


def _options(item: dict[str, Any]) -> list[str]:
    return [f"- {o.get('key')}. {_md(str(o.get('text', '')))}" for o in item.get("options") or []]


def _number(value: float | int | None) -> str:
    return "waits for a grade" if value is None else f"{value:g}"


def write_quiz(zf: zipfile.ZipFile, db: Session, area: Area, quiz_id: uuid.UUID) -> None:
    """One simulation as it was answered. One that is still open has the questions and the learner's draft, without
    the answer key, so that making an export never gives a simulation away."""
    quiz = db.get(Quiz, quiz_id)
    assert quiz is not None
    out = [f"# {_md(quiz.title)}", ""]
    if quiz.version > 1:
        out += [f"Version {quiz.version} of the same questions.", ""]
    if quiz.status == "submitted":
        view = quizzes.results_view(db, quiz)
        points = f"{_number(view['earned_points'])} of {view['max_points']} points"
        if view["pending_items"]:
            points += f", {view['pending_items']} answers wait for a grade"
        out += [f"Submitted {area.at(quiz.submitted_at)}. {points}.", ""]
        for i in view["items"]:
            out += [f"## {i['position']}. {_md(i['prompt'])}", "", *_options(i)]
            if i.get("options"):
                out.append("")
            answer = i["answer"] if i["kind"] == "answer" else {"dont_know": "I don't know"}.get(i["kind"] or "", "")
            out += ["Your answer:", "", _quoted(answer or "(no answer)"), ""]
            if i.get("correct_option"):
                out.append(f"Correct: {i['correct_option']}  ")
            if i.get("correct_options"):
                out.append(f"Correct: {', '.join(i['correct_options'])}  ")
            grade = f", grade {i['grade']} {GRADE_NAMES.get(i['grade'], '')}" if i["grade"] is not None else ""
            by = f", by {i['grader']['name']}" if i["grader"] else ""
            out += [f"Points: {_number(i['earned'])} of {i['points']}{grade}{by}", ""]
            if i["feedback"]:
                out += [_quoted(i["feedback"]), ""]
    else:
        view = quizzes.form_view(db, quiz)
        out += ["Not submitted yet, so the correct answers are not here.", ""]
        for i in view["items"]:
            draft = view["draft"].get(i["question_id"]) or {}
            picked = draft.get("text") or draft.get("option") or ", ".join(draft.get("options") or [])
            out += [f"## {i['position']}. {_md(i['prompt'])}", "", *_options(i)]
            if i.get("options"):
                out.append("")
            out += ["Your draft:", "", _quoted(picked or "(nothing yet)"), ""]
    name = f"{area.dated(quiz.submitted_at or quiz.created_at, quiz.title, 'simulation')}.md"
    put(zf, area, area.names.take(f"{area.folder(quiz.course_id)}/simulations", name), "\n".join(out).rstrip() + "\n")


# ---------------------------------------------------------------- facts, study sessions


FACT_COLUMNS = [
    "group",
    "question",
    "answer",
    "also accepted",
    "state",
    "next review",
    "reviews",
    "missed",
    "added by",
]
FACT_ANSWER_COLUMNS = ["answered_at", "question", "your_answer", "result", "your_decision", "passed", "counts"]


def write_facts(zf: zipfile.ZipFile, db: Session, area: Area, course_id: uuid.UUID) -> int:
    where = area.mine(Fact, course_id)
    if db.scalar(select(Fact.id).where(where).limit(1)) is None:
        return 0
    facts = select(Fact).where(where).order_by(Fact.group_name.nulls_last(), Fact.created_at, Fact.id)
    n = put_csv(
        zf,
        area,
        f"{area.folder(course_id)}/facts.csv",
        FACT_COLUMNS,
        (
            {
                "group": f.group_name or "",
                "question": f.prompt,
                "answer": f.answer,
                "also accepted": " | ".join(f.accepted),
                "state": f.state,
                "next review": f.due_on.isoformat() if f.due_on else "",
                "reviews": f.reviews,
                "missed": f.lapses,
                "added by": "you" if f.provenance.get("origin") == "learner" else "assistant",
            }
            for f in db.scalars(facts, execution_options={"yield_per": CHUNK})
        ),
    )
    given = select(FactAnswer, Fact.prompt).join(Fact, Fact.id == FactAnswer.fact_id).where(where)
    if db.scalar(select(FactAnswer.id).join(Fact, Fact.id == FactAnswer.fact_id).where(where).limit(1)) is not None:
        rows = db.execute(given.order_by(FactAnswer.answered_at, FactAnswer.id), execution_options={"yield_per": CHUNK})
        put_csv(
            zf,
            area,
            f"{area.folder(course_id)}/fact answers.csv",
            FACT_ANSWER_COLUMNS,
            (
                {
                    "answered_at": area.at(a.answered_at),
                    "question": prompt,
                    "your_answer": a.answer_text,
                    "result": a.result or "",
                    "your_decision": a.decision or "",
                    "passed": {True: "yes", False: "no", None: ""}[a.passed],
                    "counts": "yes" if a.counted else "no",
                }
                for a, prompt in rows
            ),
        )
    return n


def write_study_sessions(zf: zipfile.ZipFile, db: Session, area: Area, course_id: uuid.UUID) -> int:
    rows = list(
        db.scalars(
            select(StudySession)
            .where(StudySession.user_id == area.user_id, StudySession.course_id == course_id)
            .order_by(StudySession.started_at, StudySession.id)
        )
    )
    if not rows:
        return 0
    return put_csv(
        zf,
        area,
        f"{area.folder(course_id)}/study sessions.csv",
        ["started_at", "ended_at", "mode", "summary"],
        (
            {
                "started_at": area.at(s.started_at),
                "ended_at": area.at(s.ended_at),
                "mode": s.mode,
                "summary": s.summary or "",
            }
            for s in rows
        ),
    )


# ---------------------------------------------------------------- chats


def chat_ids(db: Session, area: Area) -> list[uuid.UUID]:
    return _ids(
        db,
        select(AiConversation.id)
        .where(area.mine(AiConversation))
        .order_by(AiConversation.created_at, AiConversation.id),
    )


def chat_folders(db: Session, area: Area) -> dict[uuid.UUID, list[str]]:
    rows = {f.id: f for f in db.scalars(select(AiChatFolder).where(AiChatFolder.user_id == area.user_id))}
    out: dict[uuid.UUID, list[str]] = {}
    for fid in rows:
        chain: list[str] = []
        seen: set[uuid.UUID] = set()
        cur: uuid.UUID | None = fid
        while cur in rows and cur not in seen:
            assert cur is not None
            seen.add(cur)
            chain.append(safe_name(rows[cur].name, "folder"))
            cur = rows[cur].parent_id
        out[fid] = list(reversed(chain))
    return out


def write_chat(
    zf: zipfile.ZipFile, db: Session, area: Area, folders: dict[uuid.UUID, list[str]], cid: uuid.UUID
) -> None:
    conv = db.get(AiConversation, cid)
    assert conv is not None
    view = ai_conversations.conversation_view(db, conv)
    out = [f"# {_md(conv.title)}", ""]
    if conv.course_id in area.courses:
        assert conv.course_id is not None
        out.append(f"Course: {_md(area.courses[conv.course_id])}  ")
    out += [f"Started {area.at(conv.created_at)}", ""]
    if view["material"]:
        out += ["Files it could read: " + ", ".join(_md(str(m.get("filename"))) for m in view["material"]), ""]
    for m in view["messages"]:
        when = area.at(datetime.fromisoformat(m["created_at"]))
        who = "You" if m["role"] == "user" else assistants.provider_name(conv.provider)
        model = f" ({m['model']})" if m["role"] != "user" and m["model"] else ""
        out += [f"## {who}{model}, {when}", "", m["text"], ""]
        if m["photo_ids"]:
            out += [f"Photos: {_photos(area, m['photo_ids'])}", ""]
        if m["error_code"]:
            out += ["(There was no reply to this message.)", ""]
        for ref, c in m["citations"].items():
            out.append(f"- [{ref}] {_md(str(c.get('filename')))}, {_md(str(c.get('label') or ''))}")
        if m["citations"]:
            out.append("")
    folder = "/".join([area.root, "chats", *(folders.get(conv.folder_id, []) if conv.folder_id else [])])
    name = f"{area.dated(conv.created_at, conv.title, 'chat')}.md"
    put(zf, area, area.names.take(folder, name), "\n".join(out).rstrip() + "\n")


# ---------------------------------------------------------------- Focus, History, the account


def write_focus(zf: zipfile.ZipFile, db: Session, area: Area) -> int:
    where = area.mine(FocusSession)
    if db.scalar(select(FocusSession.id).where(where).limit(1)) is None:
        return 0
    rows = db.scalars(
        select(FocusSession).where(where).order_by(FocusSession.started_at, FocusSession.id),
        execution_options={"yield_per": CHUNK},
    )
    return put_csv(
        zf,
        area,
        f"{area.root}/focus.csv",
        ["started_at", "ended_at", "course", "planned_minutes", "focused_minutes", "finished"],
        (
            {
                "started_at": area.at(s.started_at),
                "ended_at": area.at(s.ended_at),
                "course": area.courses.get(s.course_id, "") if s.course_id else "",
                "planned_minutes": s.planned_minutes,
                "focused_minutes": round(s.focused_seconds / 60),
                "finished": "yes" if s.completed else "no",
            }
            for s in rows
        ),
    )


def write_history(zf: zipfile.ZipFile, db: Session, area: Area, user: User) -> int:
    from .overview import whole_history  # imports the cloud folder's code, which sends exports

    return put_csv(
        zf,
        area,
        f"{area.root}/history.csv",
        ["at", "what", "about", "detail"],
        (
            {
                "at": area.at(datetime.fromisoformat(h["at"])),
                "what": h["text"],
                "about": h["label"] or "",
                "detail": h["detail"] or "",
            }
            for h in whole_history(db, user)
        ),
    )


PACE = {"step": "step by step", "balanced": "balanced", "chunks": "larger chunks", "auto": "your assistant adapts"}
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def account_page(db: Session, area: Area, user: User) -> str:
    def since(moment: datetime | None) -> str:
        return area.at(moment, "%Y-%m-%d") or "never"

    def yes(value: bool | None) -> str:
        return "yes" if value else "no"

    out = [
        f"# The account {user.username}",
        "",
        f"- Made: {since(user.created_at)}",
        f"- Email: {user.email or 'none'}" + (f", confirmed {since(user.email_confirmed_at)}" if user.email else ""),
        f"- Time zone: {user.timezone}",
        f"- Name on Today: {user.greeting_name or 'none'}",
        f"- Password last changed: {since(user.password_changed_at)}",
        f"- Last active: {since(user.last_active_at)}",
    ]
    if user.terms_version:
        out.append(f"- Terms of use accepted: version {user.terms_version}, {since(user.terms_accepted_at)}")
    week = ", ".join(f"{d} {m}" for d, m in zip(DAYS, user.weekly_minutes, strict=False))
    out += [
        "",
        "## How you study",
        "",
        f"- Study time in minutes: {week}",
        f"- Share for keeping up what you know: {user.maintenance_percent} %",
        f"- Share for personal interests: {user.interest_percent} %",
        f"- Assistant: {', '.join(map(str, user.assistant_mix)) or user.assistant or 'not chosen'}",
        f"- Explanation pace: {PACE.get(user.explanation_pace, user.explanation_pace)}",
        f"- Practice only on what you studied: {yes(user.learn_first)}",
        f"- Compare review schedules: {yes(shadow.wanted(user))}",
    ]
    if user.study_preferences:
        out += ["", "Your study preferences, in your words:", "", _quoted(user.study_preferences)]
    days = list(
        db.scalars(
            select(AvailabilityOverride)
            .where(AvailabilityOverride.user_id == user.id)
            .order_by(AvailabilityOverride.day)
        )
    )
    if days:
        out += ["", "Days with another study time:", ""]
        out += [f"- {d.day.isoformat()}: {d.minutes} minutes{f' ({_md(d.note)})' if d.note else ''}" for d in days]
    groups = list(
        db.scalars(
            select(CourseGroup)
            .where(CourseGroup.user_id == user.id, CourseGroup.deleted_at.is_(None))
            .order_by(CourseGroup.position, CourseGroup.name)
        )
    )
    if groups:
        out += ["", "Where your courses belong:", "", *(f"- {_md(g.name)} ({g.kind})" for g in groups)]

    out += ["", "## What opens your account", "", "- Your password"]
    passkeys = list(db.scalars(select(Passkey).where(Passkey.user_id == user.id).order_by(Passkey.created_at)))
    out += [
        f"- Passkey {_md(p.name)}: added {since(p.created_at)}, last used {since(p.last_used_at)}" for p in passkeys
    ]
    grants = list(db.scalars(select(OAuthGrant).where(OAuthGrant.user_id == user.id).order_by(OAuthGrant.created_at)))
    tokens = list(
        db.scalars(select(ConnectorToken).where(ConnectorToken.user_id == user.id).order_by(ConnectorToken.created_at))
    )
    if grants or tokens:
        out += ["", "## Assistants you connected", ""]
        out += [
            f"- {_md(g.client_name)}: signed in {since(g.created_at)}, last used {since(g.last_used_at)}"
            + (f", ended {since(g.ended_at)}" if g.ended_at else "")
            for g in grants
        ]
        out += [
            f"- {_md(t.label)} (token): made {since(t.created_at)}, last used {since(t.last_used_at)}"
            + (f", revoked {since(t.revoked_at)}" if t.revoked_at else "")
            for t in tokens
        ]
    if drive := db.get(DriveConnection, user.id):
        out += ["", "## Your cloud folder", "", f"- {drive.provider}, files copied there: {yes(drive.mirror)}"]
    if grading := db.get(AiGradingSettings, user.id):
        out += ["", "## Grading with your own key", "", f"- Limit: {grading.monthly_limit_usd:g} USD a month"]
        for c in db.scalars(select(AiGradingConnection).where(AiGradingConnection.user_id == user.id)):
            out.append(f"- {c.provider} at {c.base_url}")
        out.append("- What it cost: ai usage.csv. The key itself is not in an export.")
    return "\n".join(out) + "\n"


def write_account(zf: zipfile.ZipFile, db: Session, area: Area, user: User) -> None:
    put(zf, area, f"{area.root}/account/account.md", account_page(db, area, user))
    where = AiUsageLedger.user_id == user.id
    if db.scalar(select(AiUsageLedger.id).where(where).limit(1)) is None:
        return
    rows = db.scalars(
        select(AiUsageLedger).where(where).order_by(AiUsageLedger.created_at, AiUsageLedger.id),
        execution_options={"yield_per": CHUNK},
    )
    columns = ["at", "provider", "model", "task", "input_tokens", "output_tokens", "cost_usd", "outcome"]
    put_csv(
        zf,
        area,
        f"{area.root}/account/ai usage.csv",
        columns,
        (
            {
                "at": area.at(u.created_at),
                "provider": u.provider,
                "model": u.model,
                "task": u.task,
                "input_tokens": u.input_tokens,
                "output_tokens": u.output_tokens,
                "cost_usd": u.cost_usd,
                "outcome": u.outcome,
            }
            for u in rows
        ),
    )
