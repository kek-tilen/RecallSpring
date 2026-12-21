"""Changes an assistant proposes and only the learner confirms (2026-12-06, migration 0064).

An assistant may propose to archive, move, delete, merge or restore, never do it. RecallSpring checks that everything
belongs to the learner, keeps what each item was, and shows the proposal as a form in the chat (or on Today). The
learner's click checks every item again and does the change with the app's own logic, all or nothing; anything that
changed in between makes it stale and nothing happens. Undo runs the reverse for 30 days. Deleting is the app's soft
delete (Recently deleted, 30 days); deleting a course needs its name typed, as in the app. Permanent deletion is never
proposed.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..models import (
    ChangeProposal,
    Course,
    CourseGroup,
    Fact,
    Quiz,
    Source,
    SourceFolder,
    StudyTarget,
    StudyTargetScope,
    TargetProfile,
    User,
)
from . import course_delete, folders, overview
from . import facts as facts_svc
from . import groups as groups_svc
from . import targets as target_svc
from .events import audit

TTL = timedelta(hours=24)
UNDO_DAYS = 30
MAX_ITEMS = 50
FILE_KINDS = ("archive_files", "unarchive_files", "move_files")
FOLDER_KINDS = ("archive_folder", "unarchive_folder")
COURSE_KINDS = ("archive_course", "unarchive_course", "delete_course", "restore_course")
EXAM_KINDS = ("delete_exam", "restore_exam", "merge_exams")
FACT_KINDS = ("delete_facts", "restore_facts")
GROUP_KINDS = ("archive_group", "unarchive_group")  # a semester, faculty, ... with its courses (2026-12-21)


def _n(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


# ---------------------------------------------------------------- what each item is now


def _source(db: Session, user: User, sid: uuid.UUID) -> Source | None:
    return db.scalar(select(Source).where(Source.id == sid, Source.user_id == user.id, Source.deleted_at.is_(None)))


def _state(db: Session, user: User, kind: str, item_id: uuid.UUID) -> dict[str, Any] | None:
    """What an item is now, compared with what it was when proposed; None when it is gone (or not the learner's)."""
    if kind in FILE_KINDS:
        s = _source(db, user, item_id)
        if s is None:
            return None
        return {"archived": s.archived_at is not None, "folder_id": str(s.folder_id) if s.folder_id else None}
    if kind in FOLDER_KINDS:
        f = db.scalar(
            select(SourceFolder).where(
                SourceFolder.id == item_id, SourceFolder.user_id == user.id, SourceFolder.deleted_at.is_(None)
            )
        )
        return None if f is None else {"archived": f.archived_at is not None, "revision": f.revision}
    if kind in COURSE_KINDS:
        c = db.scalar(select(Course).where(Course.id == item_id, Course.user_id == user.id))
        if c is None:
            return None
        return {"status": c.status, "deleted": c.deleted_at is not None, "title": c.title}
    if kind in EXAM_KINDS:
        t = db.scalar(select(StudyTarget).where(StudyTarget.id == item_id, StudyTarget.user_id == user.id))
        return None if t is None else {"deleted": t.deleted_at is not None, "revision": t.revision}
    if kind in GROUP_KINDS:
        g = db.scalar(
            select(CourseGroup).where(
                CourseGroup.id == item_id, CourseGroup.user_id == user.id, CourseGroup.deleted_at.is_(None)
            )
        )
        if g is None:
            return None
        ids = groups_svc.descendants(db, user.id, g.id)
        inside = groups_svc.courses_inside(db, user.id, ids, "active" if kind == "archive_group" else "archived")
        return {"status": g.status, "revision": g.revision, "courses": sorted(str(c.id) for c in inside)}
    f = db.scalar(select(Fact).where(Fact.id == item_id, Fact.user_id == user.id))
    return None if f is None else {"deleted": f.deleted_at is not None, "prompt": f.prompt, "answer": f.answer}


# ---------------------------------------------------------------- proposing


def _items(
    db: Session, user: User, kind: str, ids: list[uuid.UUID], now: datetime
) -> tuple[list[dict], uuid.UUID | None]:
    """Each item's label and state, and the course it belongs to (none for a group, which holds several). 404 for
    anything that is not the learner's or is not in the state the change needs."""
    out: list[dict] = []
    courses: set[uuid.UUID] = set()
    if kind in FILE_KINDS:
        tree = folders.tree(db, user.id)
        for sid in ids:
            s = _source(db, user, sid)
            if s is None:
                raise ApiError(404, "not_found", "File not found.")
            if kind == "archive_files" and s.archived_at is not None:
                raise ApiError(409, "already_archived", f"{s.filename} is archived already.")
            if kind == "unarchive_files" and s.archived_at is None:
                raise ApiError(409, "not_archived", f"{s.filename} is not archived.")
            courses.add(s.course_id)
            out.append({"id": str(s.id), "label": s.filename, "where": tree.path(s.folder_id)})
    elif kind in FOLDER_KINDS:
        tree = folders.tree(db, user.id)
        for fid in ids:
            f = folders.get(db, user.id, fid)
            if (f.archived_at is not None) == (kind == "archive_folder"):
                raise ApiError(409, "nothing_to_change", "The folder is already like that.")
            courses.add(f.course_id)
            out.append({"id": str(f.id), "label": tree.path(f.id) or f.name})
    elif kind in COURSE_KINDS:
        for cid in ids:
            c = db.scalar(select(Course).where(Course.id == cid, Course.user_id == user.id))
            ok = (
                c is not None
                and {
                    "archive_course": c.deleted_at is None and c.status == "active",
                    "unarchive_course": c.deleted_at is None and c.status == "archived",
                    "delete_course": c.deleted_at is None,
                    "restore_course": c.deleted_at is not None
                    and c.deleted_at >= now - timedelta(days=course_delete.RESTORE_DAYS),
                }[kind]
            )
            if c is None or not ok:
                raise ApiError(404, "not_found", "Course not found.")
            courses.add(c.id)
            item: dict[str, Any] = {"id": str(c.id), "label": c.title}
            if kind == "delete_course":
                item["counts"] = course_delete.contents(db, c)
            out.append(item)
    elif kind in EXAM_KINDS:
        for tid in ids:
            t = db.scalar(select(StudyTarget).where(StudyTarget.id == tid, StudyTarget.user_id == user.id))
            want_deleted = kind == "restore_exam"
            if t is None or (t.deleted_at is not None) != want_deleted:
                raise ApiError(404, "not_found", "Exam not found.")
            if want_deleted and t.deleted_at < now - timedelta(days=UNDO_DAYS):
                raise ApiError(409, "restore_period_over", "Deleted exams can be restored for 30 days.")
            courses.add(t.course_id)
            out.append({"id": str(t.id), "label": t.name, "date": t.due_date.isoformat() if t.due_date else None})
    elif kind in GROUP_KINDS:
        g = groups_svc.get(db, user.id, ids[0])
        if g.kind == "interest":
            raise ApiError(422, "interest_group", "An interest group is not archived; its interests stay as they are.")
        if (g.status == "archived") == (kind == "archive_group"):
            raise ApiError(409, "nothing_to_change", "The group is already like that.")
        below = groups_svc.descendants(db, user.id, g.id)
        inside = groups_svc.courses_inside(db, user.id, below, "active" if kind == "archive_group" else "archived")
        label = " › ".join(overview.group_path(db, g.id)) or g.name
        out.append({"id": str(g.id), "label": label, "courses": [c.title for c in inside][:20], "count": len(inside)})
        out[0]["was"] = _state(db, user, kind, g.id)
        return out, None
    else:
        for fid in ids:
            f = db.scalar(select(Fact).where(Fact.id == fid, Fact.user_id == user.id))
            if f is None or (f.deleted_at is not None) != (kind == "restore_facts"):
                raise ApiError(404, "not_found", "Fact not found.")
            courses.add(f.course_id)
            out.append({"id": str(f.id), "label": f.prompt})
    if len(courses) != 1:
        raise ApiError(422, "one_course_at_a_time", "Propose a change for one course at a time.")
    for item in out:
        item["was"] = _state(db, user, kind, uuid.UUID(item["id"]))
    return out, courses.pop()


def propose(
    db: Session,
    user: User,
    kind: str,
    ids: list[uuid.UUID],
    params: dict[str, Any],
    proposed_by: str,
    now: datetime,
    request_id: str | None,
) -> ChangeProposal:
    ids = list(dict.fromkeys(ids))
    if not ids or len(ids) > MAX_ITEMS:
        raise ApiError(422, "items_count", f"Propose 1 to {MAX_ITEMS} things at a time.")
    single = kind in FOLDER_KINDS + COURSE_KINDS + EXAM_KINDS + GROUP_KINDS
    if single and len(ids) != 1:
        raise ApiError(422, "one_at_a_time", "Folders, courses, exams and groups are proposed one at a time.")
    items, course_id = _items(db, user, kind, ids, now)
    course = db.get(Course, course_id) if course_id else None
    assert course is not None or kind in GROUP_KINDS
    kept: dict[str, Any] = {}
    if kind == "move_files":
        folder_id, path = params.get("folder_id"), (params.get("folder") or "").strip()
        if folder_id:
            f = folders.get(db, user.id, uuid.UUID(str(folder_id)))
            if f.course_id != course_id:
                raise ApiError(409, "different_course", "Files can only move into folders of their own course.")
            kept = {"folder_id": str(f.id), "to": folders.tree(db, user.id).path(f.id)}
        elif path:
            if len(path) > 600:
                raise ApiError(422, "folder_too_long", "The folder path is too long.")
            kept = {
                "folder": path,
                "to": " / ".join(p.strip() for p in path.replace("\\", "/").split("/") if p.strip()),
            }
        else:
            kept = {"to": None}  # the course's top level
        if all(i["was"]["folder_id"] == kept.get("folder_id") and "folder" not in kept for i in items):
            raise ApiError(409, "nothing_to_change", "The files are there already.")
    if kind == "merge_exams":
        into_id = params.get("into_id")
        if not into_id:
            raise ApiError(422, "into_required", "Say which exam to keep (into_id).")
        into = db.scalar(
            select(StudyTarget).where(
                StudyTarget.id == uuid.UUID(str(into_id)),
                StudyTarget.user_id == user.id,
                StudyTarget.deleted_at.is_(None),
            )
        )
        if into is None:
            raise ApiError(404, "not_found", "Exam not found.")
        if str(into.id) == items[0]["id"]:
            raise ApiError(422, "same_target", "Choose two different exams to merge.")
        if into.course_id != course_id:
            raise ApiError(422, "different_courses", "Only exams of the same course can be merged.")
        kept = {
            "into_id": str(into.id),
            "into": into.name,
            "into_date": into.due_date.isoformat() if into.due_date else None,
            "into_was": _state(db, user, kind, into.id),
        }
    p = ChangeProposal(
        user_id=user.id,
        course_id=course_id,
        kind=kind,
        title=_title(kind, items, course, kept),
        items=items,
        params=kept,
        proposed_by=proposed_by[:160],
        state="waiting",
        result={},
        created_at=now,
        expires_at=now + TTL,
    )
    db.add(p)
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="proposal.made",
        target_type="change_proposal",
        target_id=p.id,
        details={"kind": kind, "items": len(items), "by": p.proposed_by},
        request_id=request_id,
    )
    return p


def _title(kind: str, items: list[dict], course: Course | None, params: dict[str, Any]) -> str:
    n = len(items)
    first = items[0]["label"]
    if kind in GROUP_KINDS:
        return (f"Archive {first} with its courses" if kind == "archive_group" else f"Bring back {first}")[:300]
    assert course is not None
    return {
        "archive_files": f"Archive {_n(n, 'file')} in {course.title}",
        "unarchive_files": f"Bring back {_n(n, 'file')} in {course.title}",
        "move_files": f"Move {_n(n, 'file')} in {course.title}",
        "archive_folder": f"Archive the folder {first}",
        "unarchive_folder": f"Bring back the folder {first}",
        "archive_course": f"Archive the course {first}",
        "unarchive_course": f"Bring back the course {first}",
        "delete_course": f"Delete the course {first}",
        "restore_course": f"Restore the course {first}",
        "delete_exam": f"Delete the exam {first} in {course.title}",
        "restore_exam": f"Restore the exam {first} in {course.title}",
        "merge_exams": f"Merge two exam entries in {course.title}",
        "delete_facts": f"Delete {_n(n, 'fact')} in {course.title}",
        "restore_facts": f"Restore {_n(n, 'fact')} in {course.title}",
    }[kind][:300]


# ---------------------------------------------------------------- the learner's click


def owned_proposal(db: Session, user: User, proposal_id: uuid.UUID, *, lock: bool = False) -> ChangeProposal:
    stmt = select(ChangeProposal).where(ChangeProposal.id == proposal_id, ChangeProposal.user_id == user.id)
    p = db.scalar(stmt.with_for_update() if lock else stmt)
    if p is None:
        raise ApiError(404, "not_found", "Proposal not found.")
    return p


def _expire(p: ChangeProposal, now: datetime) -> None:
    if p.state == "waiting" and p.expires_at <= now:
        p.state = "expired"


def decline(db: Session, user: User, p: ChangeProposal, now: datetime, request_id: str | None) -> None:
    _expire(p, now)
    if p.state != "waiting":
        return
    p.state, p.decided_at = "declined", now
    audit(
        db,
        actor_id=user.id,
        action="proposal.declined",
        target_type="change_proposal",
        target_id=p.id,
        details={"kind": p.kind},
        request_id=request_id,
    )


def confirm(
    db: Session, user: User, p: ChangeProposal, now: datetime, request_id: str, confirm_title: str | None = None
) -> None:
    """Check every item again and do the change, all or nothing. Raises 409 when it is no longer waiting; a changed
    item makes it stale (saved) and nothing is done."""
    _expire(p, now)
    if p.state != "waiting":
        raise ApiError(409, f"proposal_{p.state}", f"This proposal is {p.state}; nothing was done.")
    changed = [i["label"] for i in p.items if _state(db, user, p.kind, uuid.UUID(i["id"])) != i["was"]]
    if p.kind == "merge_exams" and _state(db, user, p.kind, uuid.UUID(p.params["into_id"])) != p.params["into_was"]:
        changed.append(p.params["into"])
    if changed:
        p.state, p.decided_at, p.result = "stale", now, {"changed": changed[:10]}
        return
    ids = [uuid.UUID(i["id"]) for i in p.items]
    result = _do(db, user, p, ids, now, request_id, confirm_title)
    p.state, p.decided_at, p.result = "done", now, result
    audit(
        db,
        actor_id=user.id,
        action="proposal.confirmed",
        target_type="change_proposal",
        target_id=p.id,
        details={"kind": p.kind, "items": len(ids), "by": p.proposed_by},
        request_id=request_id,
    )


def _do(
    db: Session,
    user: User,
    p: ChangeProposal,
    ids: list[uuid.UUID],
    now: datetime,
    request_id: str,
    confirm_title: str | None,
) -> dict[str, Any]:
    kind = p.kind
    if kind in ("archive_files", "unarchive_files"):
        folders.archive_sources(db, user, ids, kind == "archive_files", request_id)
        return {}
    if kind == "move_files":
        before = {i["id"]: i["was"]["folder_id"] for i in p.items}
        if "folder_id" in p.params:
            target = uuid.UUID(p.params["folder_id"])
        elif "folder" in p.params:
            made = folders.resolve_path(db, user, p.course_id, p.params["folder"], request_id, via="proposal")
            target = made.id if made else None
        else:
            target = None
        folders.move_sources(db, user, ids, target, request_id)
        return {"from": before, "to_id": str(target) if target else None}
    if kind in FOLDER_KINDS:
        folders.set_archived(
            db, user, folders.get(db, user.id, ids[0], lock=True), kind == "archive_folder", request_id
        )
        return {}
    if kind in ("archive_course", "unarchive_course"):
        _course_status(db, user, ids[0], "archived" if kind == "archive_course" else "active", request_id)
        return {}
    if kind == "delete_course":
        course_delete.delete_course(db, user, ids[0], confirm_title or "", request_id)
        return {}
    if kind == "restore_course":
        course_delete.restore_course(db, user, ids[0], request_id)
        return {}
    if kind == "delete_exam":
        target_svc.delete_target(db, user, ids[0], request_id, now)
        return {}
    if kind == "restore_exam":
        target_svc.restore_target(db, user, ids[0], request_id)
        return {}
    if kind == "merge_exams":
        return _merge(db, user, ids[0], uuid.UUID(p.params["into_id"]), now, request_id)
    if kind in GROUP_KINDS:
        root = groups_svc.get(db, user.id, ids[0], lock=True)
        return groups_svc.set_archived(db, user, root, kind == "archive_group", now, request_id, via="proposal")
    for fid in ids:
        fact = facts_svc.owned_fact(db, user.id, fid, deleted=kind == "restore_facts")
        (facts_svc.remove if kind == "delete_facts" else facts_svc.restore)(db, user, fact, now, request_id)
    return {}


def _course_status(db: Session, user: User, course_id: uuid.UUID, status: str, request_id: str | None) -> None:
    course = db.scalar(select(Course).where(Course.id == course_id, Course.user_id == user.id).with_for_update())
    if course is None or course.deleted_at is not None:
        raise ApiError(404, "not_found", "Course not found.")
    if course.status == status:
        return
    before = course.status
    course.status = status
    course.revision += 1
    audit(
        db,
        actor_id=user.id,
        action="course.updated",
        target_type="course",
        target_id=course.id,
        details={"status": {"from": before, "to": status}, "via": "proposal"},
        request_id=request_id,
    )


def _merge(
    db: Session, user: User, source_id: uuid.UUID, into_id: uuid.UUID, now: datetime, request_id: str
) -> dict[str, Any]:
    """The app's merge, keeping what is needed to take it apart again."""
    into = db.get(StudyTarget, into_id)
    assert into is not None
    profiles = [str(i) for i in db.scalars(select(TargetProfile.id).where(TargetProfile.target_id == source_id))]
    quizzes = [str(i) for i in db.scalars(select(Quiz.id).where(Quiz.target_id == source_id))]
    scope_before = set(db.scalars(select(StudyTargetScope.id).where(StudyTargetScope.target_id == into_id)))
    notes_before = into.notes
    target_svc.merge_targets(db, user, source_id, into_id, request_id, now)
    copied = [
        str(i)
        for i in db.scalars(select(StudyTargetScope.id).where(StudyTargetScope.target_id == into_id))
        if i not in scope_before
    ]
    return {"profiles": profiles, "quizzes": quizzes, "copied_scope": copied, "into_notes_before": notes_before}


# ---------------------------------------------------------------- undo


def can_undo(p: ChangeProposal, now: datetime) -> bool:
    return p.state == "done" and p.decided_at is not None and p.decided_at >= now - timedelta(days=UNDO_DAYS)


def undo(db: Session, user: User, p: ChangeProposal, now: datetime, request_id: str) -> None:
    """The reverse of a confirmed change, within 30 days. The app's own checks apply (e.g. a course deleted since)."""
    if not can_undo(p, now):
        raise ApiError(409, "cannot_undo", "This change can no longer be undone here.")
    ids = [uuid.UUID(i["id"]) for i in p.items]
    kind = p.kind
    if kind in ("archive_files", "unarchive_files"):
        folders.archive_sources(db, user, ids, kind != "archive_files", request_id)
    elif kind == "move_files":
        by_folder: dict[str | None, list[uuid.UUID]] = {}
        for sid, fid in p.result.get("from", {}).items():
            by_folder.setdefault(fid, []).append(uuid.UUID(sid))
        for fid, sids in by_folder.items():
            alive = fid is not None and db.scalar(
                select(SourceFolder.id).where(SourceFolder.id == uuid.UUID(fid), SourceFolder.deleted_at.is_(None))
            )
            folders.move_sources(db, user, sids, uuid.UUID(fid) if alive else None, request_id)
    elif kind in FOLDER_KINDS:
        folders.set_archived(
            db, user, folders.get(db, user.id, ids[0], lock=True), kind != "archive_folder", request_id
        )
    elif kind in ("archive_course", "unarchive_course"):
        _course_status(db, user, ids[0], "active" if kind == "archive_course" else "archived", request_id)
    elif kind == "delete_course":
        course_delete.restore_course(db, user, ids[0], request_id)
    elif kind == "restore_course":
        course = db.get(Course, ids[0])
        course_delete.delete_course(db, user, ids[0], course.title if course else "", request_id)
    elif kind == "delete_exam":
        target_svc.restore_target(db, user, ids[0], request_id)
    elif kind == "restore_exam":
        target_svc.delete_target(db, user, ids[0], request_id, now)
    elif kind == "merge_exams":
        _unmerge(db, user, p, ids[0], request_id)
    elif kind in GROUP_KINDS:  # exactly what the click changed: a course archived on its own since stays so
        root = groups_svc.get(db, user.id, ids[0], lock=True)
        groups_svc.set_archived(
            db,
            user,
            root,
            kind != "archive_group",
            now,
            request_id,
            groups=[uuid.UUID(i) for i in p.result.get("groups", [])],
            courses=[uuid.UUID(i) for i in p.result.get("courses", [])],
            via="undo",
        )
    else:
        for fid in ids:
            fact = facts_svc.owned_fact(db, user.id, fid, deleted=kind == "delete_facts")
            (facts_svc.restore if kind == "delete_facts" else facts_svc.remove)(db, user, fact, now, request_id)
    p.state, p.undone_at = "undone", now
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="proposal.undone",
        target_type="change_proposal",
        target_id=p.id,
        details={"kind": kind, "items": len(ids)},
        request_id=request_id,
    )


def _unmerge(db: Session, user: User, p: ChangeProposal, source_id: uuid.UUID, request_id: str) -> None:
    source = db.scalar(
        select(StudyTarget).where(StudyTarget.id == source_id, StudyTarget.user_id == user.id).with_for_update()
    )
    into = db.scalar(
        select(StudyTarget)
        .where(StudyTarget.id == uuid.UUID(p.params["into_id"]), StudyTarget.user_id == user.id)
        .with_for_update()
    )
    if source is None or into is None or into.deleted_at is not None:
        raise ApiError(409, "cannot_undo", "One of the two exams was changed or deleted since.")
    r = p.result
    for profile in db.scalars(select(TargetProfile).where(TargetProfile.id.in_([uuid.UUID(i) for i in r["profiles"]]))):
        profile.target_id = source.id
    for quiz in db.scalars(select(Quiz).where(Quiz.id.in_([uuid.UUID(i) for i in r["quizzes"]]))):
        quiz.target_id = source.id
    for row in db.scalars(
        select(StudyTargetScope).where(StudyTargetScope.id.in_([uuid.UUID(i) for i in r["copied_scope"]]))
    ):
        db.delete(row)  # copies made by the merge; the original rows stayed with the merged exam
    into.notes = r["into_notes_before"]
    into.revision += 1
    source.deleted_at = None
    source.revision += 1
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="target.unmerged",
        target_type="study_target",
        target_id=into.id,
        details={"restored": str(source.id), "profiles": len(r["profiles"]), "simulations": len(r["quizzes"])},
        request_id=request_id,
    )


# ---------------------------------------------------------------- views


def view(db: Session, p: ChangeProposal, now: datetime) -> dict[str, Any]:
    _expire(p, now)
    kind = p.kind
    notes: list[dict[str, str]] = []
    if kind == "move_files":
        if "folder" in p.params and "folder_id" not in p.params:
            notes.append({"tone": "plain", "text": "Folders that do not exist yet are made when you confirm."})
        notes.append({"tone": "keep", "text": "Can be undone here afterwards."})
    elif kind in ("archive_files", "archive_folder"):
        notes.append(
            {"tone": "plain", "text": "Archived material leaves the library and search but nothing is deleted. "
             "Find it under Archived."}
        )  # fmt: skip
    elif kind == "archive_course":
        notes.append(
            {"tone": "plain", "text": "An archived course leaves the daily plan; with long-term retention its due "
             "reviews stay as maintenance. Nothing is deleted."}
        )  # fmt: skip
    elif kind == "delete_course":
        notes.append(
            {"tone": "danger", "text": "It moves to Recently deleted and can be restored there for 30 days. After "
             "that it is gone. To confirm, type the course's name."}
        )  # fmt: skip
    elif kind in ("delete_exam", "delete_facts"):
        notes.append({"tone": "danger", "text": "It moves to Recently deleted and can be restored for 30 days."})
    elif kind == "merge_exams":
        notes.append(
            {"tone": "keep", "text": "Its exam analyses and simulations move over and it is removed. Can be undone "
             "here for 30 days."}
        )  # fmt: skip
    elif kind in GROUP_KINDS:
        item = p.items[0]
        names = ", ".join(item.get("courses", []))
        more = item.get("count", 0) - len(item.get("courses", []))
        listed = f": {names}{f' and {more} more' if more > 0 else ''}" if names else ""
        if kind == "archive_group":
            text = (
                f"{_n(item.get('count', 0), 'course')} inside go to the archive{listed}. They leave the daily plan; "
                "with long-term retention their due reviews stay as maintenance. Nothing is deleted."
            )
        else:
            text = f"{_n(item.get('count', 0), 'course')} inside come back{listed}."
        notes.append({"tone": "plain", "text": text})
        notes.append({"tone": "keep", "text": "Can be undone here for 30 days."})
    n = len(p.items)
    label = {
        "archive_files": f"Archive {_n(n, 'file')}",
        "unarchive_files": f"Bring back {_n(n, 'file')}",
        "move_files": f"Move {_n(n, 'file')}",
        "archive_folder": "Archive the folder",
        "unarchive_folder": "Bring back the folder",
        "archive_course": "Archive the course",
        "unarchive_course": "Bring back the course",
        "delete_course": f"Delete {p.items[0]['label']}",
        "restore_course": "Restore the course",
        "delete_exam": "Delete the exam",
        "restore_exam": "Restore the exam",
        "merge_exams": "Merge",
        "delete_facts": f"Delete {_n(n, 'fact')}",
        "restore_facts": f"Restore {_n(n, 'fact')}",
        "archive_group": "Archive",
        "unarchive_group": "Bring back",
    }[kind]
    return {
        "id": str(p.id),
        "kind": kind,
        "state": p.state,
        "title": p.title,
        "course_id": str(p.course_id) if p.course_id else None,
        "items": [{k: v for k, v in i.items() if k not in ("was", "courses", "count")} for i in p.items],
        "params": {k: v for k, v in p.params.items() if k not in ("into_was",)},
        "notes": notes,
        "confirm_label": label,
        "danger": kind in ("delete_course", "delete_exam", "delete_facts"),
        "type_to_confirm": p.items[0]["label"] if kind == "delete_course" else None,
        "proposed_by": p.proposed_by,
        "created_at": p.created_at.isoformat(),
        "expires_at": p.expires_at.isoformat(),
        "decided_at": p.decided_at.isoformat() if p.decided_at else None,
        "changed": p.result.get("changed") if p.state == "stale" else None,
        "can_undo": can_undo(p, now),
    }


def waiting(db: Session, user: User, now: datetime) -> list[dict[str, Any]]:
    """Proposals waiting for the learner's OK (for Today), newest first."""
    rows = db.scalars(
        select(ChangeProposal)
        .where(ChangeProposal.user_id == user.id, ChangeProposal.state == "waiting", ChangeProposal.expires_at > now)
        .order_by(ChangeProposal.created_at.desc())
        .limit(20)
    )
    return [view(db, p, now) for p in rows]


def recent(db: Session, user: User, now: datetime) -> list[dict[str, Any]]:
    """Confirmed changes that can still be undone (History, 30 days), newest first."""
    rows = db.scalars(
        select(ChangeProposal)
        .where(
            ChangeProposal.user_id == user.id,
            ChangeProposal.state == "done",
            ChangeProposal.decided_at >= now - timedelta(days=UNDO_DAYS),
        )
        .order_by(ChangeProposal.decided_at.desc())
        .limit(50)
    )
    return [view(db, p, now) for p in rows]
