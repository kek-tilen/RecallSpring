"""Archiving a group (semester, faculty, ...) with everything inside it: nested groups and their courses. Shared by
the app (POST /groups/{id}/archive) and the changes an assistant proposes (2026-12-21). Reversible; nothing is
deleted."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..models import Course, CourseGroup, User
from .events import audit


def get(db: Session, user_id: uuid.UUID, group_id: uuid.UUID, *, lock: bool = False) -> CourseGroup:
    group = db.get(CourseGroup, group_id, with_for_update=lock)
    if group is None or group.user_id != user_id or group.deleted_at is not None:
        raise ApiError(404, "not_found", "Group not found.")
    return group


def descendants(db: Session, user_id: uuid.UUID, root: uuid.UUID) -> list[uuid.UUID]:
    """The group and every group below it."""
    ids, frontier = [root], [root]
    while frontier:
        frontier = list(
            db.scalars(
                select(CourseGroup.id).where(
                    CourseGroup.user_id == user_id,
                    CourseGroup.parent_id.in_(frontier),
                    CourseGroup.deleted_at.is_(None),
                )
            )
        )
        ids += frontier
    return ids


def courses_inside(db: Session, user_id: uuid.UUID, ids: list[uuid.UUID], status: str) -> list[Course]:
    return list(
        db.scalars(
            select(Course)
            .where(
                Course.user_id == user_id,
                Course.group_id.in_(ids),
                Course.deleted_at.is_(None),
                Course.status == status,
            )
            .order_by(Course.title)
        )
    )


def set_archived(
    db: Session,
    user: User,
    root: CourseGroup,
    archived: bool,
    now: datetime,
    request_id: str | None,
    *,
    groups: list[uuid.UUID] | None = None,
    courses: list[uuid.UUID] | None = None,
    via: str | None = None,
) -> dict[str, list[str]]:
    """Archive (or bring back) the groups and their courses. Without ``groups``/``courses``: the group and everything
    below it whose state differs. With them (an undo): exactly those, so courses archived on their own stay so.
    Returns the ids it changed."""
    group_ids = groups if groups is not None else descendants(db, user.id, root.id)
    to_group, from_course, to_course = (
        ("archived", "active", "archived") if archived else ("active", "archived", "active")
    )
    changed_groups: list[str] = []
    for group in db.scalars(
        select(CourseGroup)
        .where(CourseGroup.user_id == user.id, CourseGroup.id.in_(group_ids), CourseGroup.deleted_at.is_(None))
        .with_for_update()
    ):
        if group.status != to_group:
            group.status = to_group
            group.archived_at = now if archived else None
            group.revision += 1
            changed_groups.append(str(group.id))
    stmt = select(Course).where(Course.user_id == user.id, Course.deleted_at.is_(None), Course.status == from_course)
    stmt = stmt.where(Course.id.in_(courses)) if courses is not None else stmt.where(Course.group_id.in_(group_ids))
    changed: list[str] = []
    for course in db.scalars(stmt.with_for_update()):
        course.status = to_course
        course.revision += 1
        changed.append(str(course.id))
    db.flush()
    audit(
        db,
        actor_id=user.id,
        action="group.archived" if archived else "group.restored",
        target_type="course_group",
        target_id=root.id,
        details={"groups": len(group_ids), "courses": changed, **({"via": via} if via else {})},
        request_id=request_id,
    )
    return {"groups": changed_groups, "courses": changed}
