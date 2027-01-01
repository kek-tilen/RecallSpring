from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import clock, limits
from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, csrf_ctx, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..ingest import jobs, pages, waveform
from ..ingest.storage import (
    PACKAGE_KINDS,
    TEXT_KINDS,
    StorageError,
    blob_path,
    check_office_package,
    check_text_encoding,
    render_key,
    sanitize_filename,
    sniff,
    spool,
    spool_bytes,
    upload_limit,
)
from ..models import Course, Job, Source, SourceSection
from ..schemas import (
    AudioChaptersIn,
    AudioPlaybackIn,
    AudioTranscriptIn,
    MaterialCategory,
    SearchHitOut,
    SearchIn,
    SearchOut,
    SectionOut,
    SectionPageOut,
    SourceOut,
    SourcePatch,
    SourcesArchiveIn,
    SourcesDeleteIn,
    SourcesMoveIn,
    SourceTextIn,
    WebSourceIn,
)
from ..services import audio as audio_svc
from ..services import folders as folder_svc
from ..services import sources as svc
from ..services.events import audit, learning_event
from ..services.ownership import owned

router = APIRouter(tags=["sources"])

MULTIPART_OVERHEAD = 64 * 1024


@router.post("/sources", status_code=201, response_model=SourceOut)
def upload_source(
    request: Request,
    course_id: uuid.UUID = Form(...),
    file: UploadFile = File(...),
    category: MaterialCategory = Form("material"),
    folder_id: uuid.UUID | None = Form(None),
    folder_path: str | None = Form(None, max_length=600),
    ctx: WriteCtx = Depends(write_ctx),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """``folder_path`` (e.g. "Week 3/Slides", from an uploaded folder) is created below ``folder_id`` if missing.

    Multipart upload of a PDF, Office or OpenDocument file, Markdown/text, CSV, subtitles, notebook, code,
    LaTeX or image file (see SUPPORTED_FILES). Extraction runs in the worker; poll GET /sources/{id}.

    In production the reverse proxy must also cap the request body (client_max_body_size)."""
    return handle_upload(request, course_id, file, ctx, db, category, folder_id, folder_path)


def handle_upload(
    request: Request,
    course_id: uuid.UUID,
    file: UploadFile,
    ctx: WriteCtx,
    db: Session,
    category: str = "material",
    folder_id: uuid.UUID | None = None,
    folder_path: str | None = None,
) -> JSONResponse:
    """Shared by the web app and the connector (local file import)."""
    filename = sanitize_filename(file.filename)
    limit = upload_limit(filename)
    declared = int(request.headers.get("content-length") or 0)
    if declared > limit + MULTIPART_OVERHEAD:
        raise svc.file_too_large(filename, limit)
    owned(db, Course, course_id, ctx.user.id)
    try:
        tmp, sha256, size = spool(file.file, limit)
    except StorageError as exc:
        if exc.code == "file_too_large":
            raise svc.file_too_large(filename, limit) from exc
        raise svc.upload_error(exc.code) from exc
    try:
        with tmp.open("rb") as fh:
            kind, mime = sniff(fh.read(16), filename)
        if kind in TEXT_KINDS or kind == "notebook":
            check_text_encoding(tmp, kind)
        elif kind in PACKAGE_KINDS:
            check_office_package(tmp, kind)
    except StorageError as exc:
        tmp.unlink(missing_ok=True)
        raise svc.upload_error(exc.code) from exc
    fingerprint = {
        "course_id": str(course_id),
        "filename": filename,
        "sha256": sha256,
        "category": category,
        "folder_id": str(folder_id) if folder_id else None,
    }
    if folder_path and folder_path.strip():
        fingerprint["folder_path"] = folder_path
    if replay := replay_if_seen(db, ctx, fingerprint):
        tmp.unlink(missing_ok=True)
        return replay
    if folder_path and folder_path.strip():
        try:
            folder = folder_svc.resolve_path(db, ctx.user, course_id, folder_path, ctx.request_id, folder_id, via="web")
        except ApiError:
            tmp.unlink(missing_ok=True)
            raise
        folder_id = folder.id if folder else folder_id
    source = svc.create_source(
        db,
        user=ctx.user,
        course_id=course_id,
        tmp=tmp,
        sha256=sha256,
        size=size,
        filename=filename,
        kind=kind,
        mime=mime,
        origin="upload",
        request_id=ctx.request_id,
        category=category,
        folder_id=folder_id,
    )
    return commit_with_response(db, ctx, fingerprint, 201, svc.source_view(db, source))


@router.post("/sources/text", status_code=201, response_model=SourceOut)
def paste_source(
    payload: SourceTextIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    return handle_paste(payload, ctx, db)


def handle_paste(payload: SourceTextIn, ctx: WriteCtx, db: Session) -> JSONResponse:
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    owned(db, Course, payload.course_id, ctx.user.id)
    ext, kind, mime = (
        (".md", "markdown", "text/markdown") if payload.format == "markdown" else (".txt", "text", "text/plain")
    )
    by_assistant = payload.written_by_assistant
    text = payload.text
    title = payload.title
    if by_assistant:
        # F3 (2026-12-04): kept apart from the learner's own notes and from the course material by its origin, its
        # name and a line at the top; the assistant saves it only after the learner said yes.
        today = clock.now().date().isoformat()
        title = ASSISTANT_PREFIX + title.replace("/", "-").replace("\\", "-")
        banner = f"Written by your assistant in the chat, not your own notes or course material. Saved on {today}."
        text = (f"> **{banner}**\n\n" if payload.format == "markdown" else f"{banner}\n\n") + text
    filename = sanitize_filename(title)
    if not filename.lower().endswith(ext):
        filename = f"{filename[: 255 - len(ext)]}{ext}"
    tmp, sha256, size = spool_bytes(text.encode("utf-8"))
    source = svc.create_source(
        db,
        user=ctx.user,
        course_id=payload.course_id,
        tmp=tmp,
        sha256=sha256,
        size=size,
        filename=filename,
        kind=kind,
        mime=mime,
        origin="assistant" if by_assistant else "paste",
        request_id=ctx.request_id,
        folder_id=payload.folder_id,
    )
    if by_assistant:
        audit(
            db,
            actor_id=ctx.user.id,
            action="source.assistant_document_added",
            target_type="source",
            target_id=source.id,
            details={"characters": len(payload.text)},
            request_id=ctx.request_id,
        )
        db.flush()
    return commit_with_response(db, ctx, payload, 201, svc.source_view(db, source))


ASSISTANT_PREFIX = "From your assistant - "


WEB_PREFIX = "From the web - "


def handle_web(payload: WebSourceIn, ctx: WriteCtx, db: Session, folder_id: uuid.UUID | None) -> JSONResponse:
    """Content an assistant read on the web, saved apart from the course material (ADR-013 §5): origin ``web``, a
    file name starting "From the web", a note at the top saying so, and the pages it came from."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    if not payload.learner_agreed:
        raise ApiError(
            422,
            "learner_not_asked",
            "Ask the learner first whether to add this from the web, and save it only after they agree.",
        )
    owned(db, Course, payload.course_id, ctx.user.id)
    today = clock.now().date().isoformat()
    links = [{"url": link.url, "title": link.title, "read_on": today} for link in payload.links]
    lines = [f"> **From the web, not from your course material.** Added on {today} after you agreed.", ">"]
    lines += [f"> - {link['title'] + ': ' if link['title'] else ''}{link['url']}" for link in links]
    filename = sanitize_filename(WEB_PREFIX + payload.title.replace("/", "-").replace("\\", "-"))
    if not filename.lower().endswith(".md"):
        filename = f"{filename[:252]}.md"
    tmp, sha256, size = spool_bytes(("\n".join(lines) + "\n\n" + payload.text).encode("utf-8"))
    source = svc.create_source(
        db,
        user=ctx.user,
        course_id=payload.course_id,
        tmp=tmp,
        sha256=sha256,
        size=size,
        filename=filename,
        kind="markdown",
        mime="text/markdown",
        origin="web",
        request_id=ctx.request_id,
        folder_id=folder_id,
    )
    source.web_links = links
    audit(
        db,
        actor_id=ctx.user.id,
        action="source.web_added",
        target_type="source",
        target_id=source.id,
        details={"links": [link["url"] for link in links]},
        request_id=ctx.request_id,
    )
    db.flush()
    return commit_with_response(db, ctx, payload, 201, svc.source_view(db, source))


@router.get("/sources", response_model=list[SourceOut])
def list_sources(
    course_id: uuid.UUID | None = None,
    archived: bool = False,
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Material, oldest first. Archived material (or material in an archived folder) only with ``archived=true``."""
    stmt = select(Source).where(Source.user_id == ctx.user.id, Source.deleted_at.is_(None))
    if course_id is not None:
        stmt = stmt.where(Source.course_id == course_id)
    t = folder_svc.tree(db, ctx.user.id)
    views = [svc.source_view(db, s, t) for s in db.scalars(stmt.order_by(Source.uploaded_at))]
    return views if archived else [v for v in views if not v["hidden"]]


@router.post("/sources/move")
def move_sources(
    payload: SourcesMoveIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """File material into one of its course's folders, or back to the course's top level."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    rows = folder_svc.move_sources(db, ctx.user, payload.source_ids, payload.folder_id, ctx.request_id)
    t = folder_svc.tree(db, ctx.user.id)
    return commit_with_response(db, ctx, payload, 200, {"sources": [svc.source_view(db, s, t) for s in rows]})


@router.post("/sources/archive")
def archive_sources(
    payload: SourcesArchiveIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Archive (hide from the library and search, keep everything) or restore material. Audited."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    rows = folder_svc.archive_sources(db, ctx.user, payload.source_ids, payload.archived, ctx.request_id)
    t = folder_svc.tree(db, ctx.user.id)
    return commit_with_response(db, ctx, payload, 200, {"sources": [svc.source_view(db, s, t) for s in rows]})


@router.post("/sources/delete")
def delete_sources(
    payload: SourcesDeleteIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Delete files: Recently deleted for 30 days, then removed for good (ADR-016 §2). Audited."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    rows = folder_svc.delete_sources(db, ctx.user, payload.source_ids, ctx.request_id)
    return commit_with_response(db, ctx, payload, 200, {"deleted": [str(s.id) for s in rows]})


@router.post("/sources/{source_id}/restore")
def restore_source(
    source_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    if replay := replay_if_seen(db, ctx, None):
        return replay
    row = folder_svc.restore_source(db, ctx.user, source_id, ctx.request_id)
    return commit_with_response(db, ctx, None, 200, svc.source_view(db, row))


@router.post("/sources/search", response_model=SearchOut)
def search(payload: SearchIn, ctx: Ctx = Depends(csrf_ctx), db: Session = Depends(get_db)) -> SearchOut:
    """Full-text search. It changes nothing; POST keeps the words out of server and proxy logs (2027-01-01)."""
    rows = svc.search_sections(db, ctx.user.id, payload.query, payload.course_id, payload.limit)
    return SearchOut(hits=[SearchHitOut(**dict(r)) for r in rows])


@router.get("/sources/limits")
def upload_limits(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Upload limits per kind of file and how much of the library is used (the web app shows both)."""
    return svc.upload_limits(db, ctx.user)


@router.get("/sources/{source_id}", response_model=SourceOut)
def get_source(source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    source = owned(db, Source, source_id, ctx.user.id)
    view = svc.source_view(db, source)
    if source.parse_state == "pending":
        view["files_ahead"] = jobs.files_ahead(db, ctx.user.id, source.id)
    return view


@router.get("/sources/{source_id}/sections", response_model=SectionPageOut)
def list_sections(
    source_id: uuid.UUID,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    page: int | None = Query(default=None, ge=1, le=100_000),
    section: uuid.UUID | None = None,
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> SectionPageOut:
    """A window of the extracted text. With ``page`` or ``section`` the window that holds that page or section
    (the web app's "Text of this slide" and citation links); ``offset`` in the answer says where it starts."""
    source = owned(db, Source, source_id, ctx.user.id)
    if page is not None or section is not None:
        offset = svc.window_offset(db, source, limit, page=page, section_id=section)
    rows, total = svc.current_sections(db, source, offset, limit)
    return SectionPageOut(
        sections=[SectionOut.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        offset=offset,
        limit=limit,
    )


@router.get("/sources/{source_id}/file")
def download_original(
    source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> FileResponse:
    """The unchanged original, always as an attachment and never sniffed or rendered inline."""
    source = owned(db, Source, source_id, ctx.user.id)
    path = blob_path(source.storage_key)
    if not path.is_file():
        raise ApiError(410, "original_missing", "The original file is no longer available.")
    return FileResponse(
        path,
        media_type=source.mime_type,
        filename=source.filename,
        content_disposition_type="attachment",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )


@router.get("/sources/{source_id}/audio")
def stream_audio(source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> FileResponse:
    """The audio file for the browser's player: inline, with byte ranges (seeking, phones) and its stored type,
    never sniffed. Only audio is served this way; every other file stays an attachment (``/file``)."""
    source = owned(db, Source, source_id, ctx.user.id)
    if source.kind != "audio":
        raise ApiError(409, "not_audio", "This file is not audio.")
    path, mime, name = blob_path(source.storage_key), source.mime_type, source.filename
    db.close()  # a long stream holds no database connection
    if not path.is_file():
        raise ApiError(410, "original_missing", "The original file is no longer available.")
    return FileResponse(
        path,
        media_type=mime,
        filename=name,
        content_disposition_type="inline",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-cache",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.get("/sources/{source_id}/waveform")
def audio_waveform(
    source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The heights the player draws as its bar (``ready``), ``preparing`` while the worker decodes, or
    ``unavailable`` (no ffmpeg here, or not decodable): then the bar is even. An audio file uploaded before ffmpeg
    was installed is queued here once."""
    source = owned(db, Source, source_id, ctx.user.id)
    if source.kind != "audio":
        raise ApiError(409, "not_audio", "This file is not audio.")
    view = waveform.view(render_key(source.user_id, source.sha256))
    if view["state"] == "preparing" and not _queued(db, source, jobs.AUDIO_WAVEFORM):
        jobs.enqueue(db, user_id=ctx.user.id, type=jobs.AUDIO_WAVEFORM, payload={"source_id": str(source.id)})
        db.commit()
    return audio_svc.chapter_view(db, source, view)


@router.put("/sources/{source_id}/chapters")
def save_chapters(
    source_id: uuid.UUID, payload: AudioChaptersIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """The learner's own chapters: an assistant's suggestion accepted (``accept_suggestion``, possibly edited), or
    chapters they edited or added. They replace the learner's earlier ones, which are kept soft-deleted."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    audio_svc.save_chapters(
        db,
        ctx.user,
        source,
        [(c.start, c.title) for c in payload.chapters],
        accept_suggestion=payload.accept_suggestion,
        now=clock.now(),
        request_id=ctx.request_id,
    )
    db.flush()
    return commit_with_response(
        db,
        ctx,
        payload,
        200,
        audio_svc.chapter_view(db, source, waveform.view(render_key(source.user_id, source.sha256))),
    )


@router.delete("/sources/{source_id}/chapters")
def reset_chapters(
    source_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Back to the file's or the transcript's chapters (the learner's own are kept soft-deleted and audited)."""
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    audio_svc.reset_chapters(db, ctx.user, source, now=clock.now(), request_id=ctx.request_id)
    view = audio_svc.chapter_view(db, source, waveform.view(render_key(source.user_id, source.sha256)))
    db.commit()
    return view


@router.delete("/sources/{source_id}/chapters/suggestion")
def dismiss_chapter_suggestion(
    source_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The learner does not want the assistant's suggested chapters."""
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    audio_svc.dismiss_suggestion(db, ctx.user, source, now=clock.now(), request_id=ctx.request_id)
    view = audio_svc.chapter_view(db, source, waveform.view(render_key(source.user_id, source.sha256)))
    db.commit()
    return view


@router.get("/sources/{source_id}/playback")
def get_playback(
    source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Where the learner stopped and the speed they listen at (the same on all their devices)."""
    return audio_svc.playback(db, ctx.user, owned(db, Source, source_id, ctx.user.id))


@router.put("/sources/{source_id}/playback")
def save_playback(
    source_id: uuid.UUID, payload: AudioPlaybackIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Saved every few seconds while playing and on pause: not audited, not learning evidence."""
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    view = audio_svc.save_playback(
        db,
        ctx.user,
        source,
        position=payload.position_seconds,
        speed=payload.speed,
        duration=payload.duration_seconds,
        now=clock.now(),
    )
    db.commit()
    return view


@router.get("/sources/{source_id}/transcript")
def get_transcript(
    source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """The linked transcript as timed cues (followed while playing) or as paragraphs."""
    return audio_svc.transcript_view(db, owned(db, Source, source_id, ctx.user.id))


@router.put("/sources/{source_id}/transcript", response_model=SourceOut)
def link_transcript(
    source_id: uuid.UUID, payload: AudioTranscriptIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Link a subtitles or text file of the learner's as this audio's transcript (null unlinks)."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    audio_svc.link_transcript(db, ctx.user, source, payload.transcript_source_id, ctx.request_id)
    return commit_with_response(db, ctx, payload, 200, svc.source_view(db, source))


PAGE_ERRORS = {
    "page_out_of_range": (404, "There is no such page or slide in this file."),
    "pages_not_ready": (409, "The pages of this file are still being prepared."),
    "no_pages": (409, "Only PDF, Word, PowerPoint and OpenDocument files have pages to show."),
    "original_missing": (410, "The original file is no longer available."),
    "pdf_encrypted": (409, "This PDF is password-protected, so its pages can't be shown."),
    "render_timeout": (504, "Drawing this page took too long. Try again."),
}


def _queued(db: Session, source: Source, job_type: str = jobs.RENDER_PAGES) -> bool:
    return (
        db.scalar(
            select(Job.id)
            .where(
                Job.type == job_type,
                Job.state.in_(("queued", "running")),
                Job.payload["source_id"].astext == str(source.id),
            )
            .limit(1)
        )
        is not None
    )


@router.get("/sources/{source_id}/pages")
def page_info(source_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Whether the file's pages can be shown, how many there are and whether they are called pages or slides.
    An Office file uploaded before pages existed (or before LibreOffice was installed) is queued here once."""
    source = owned(db, Source, source_id, ctx.user.id)
    info = pages.info(source.kind, render_key(source.user_id, source.sha256), source.page_count, source.parse_state)
    if info.state == "preparing" and source.kind != "pdf" and not _queued(db, source):
        jobs.enqueue(db, user_id=ctx.user.id, type=jobs.RENDER_PAGES, payload={"source_id": str(source.id)})
        db.commit()
    return info.as_dict()


@router.get("/sources/{source_id}/pages/{page}")
async def page_image(
    source_id: uuid.UUID,
    page: int,
    size: pages.Size = Query("screen"),
    ctx: Ctx = Depends(current_ctx),
    db: Session = Depends(get_db),
) -> FileResponse:
    """One page or slide as WebP, drawn on first view and then kept (ingest/pages.py). A page not drawn yet waits
    for a drawing slot (limits.py: two on the server, one per learner) without holding a thread meanwhile."""
    if not 1 <= page <= 100_000:
        raise ApiError(404, "page_out_of_range", PAGE_ERRORS["page_out_of_range"][1])
    kind, sha, original = await run_in_threadpool(_page_file, db, ctx.user.id, source_id)
    path = pages.drawn(sha, page, size)
    if path is None:
        async with limits.drawing.slot(ctx.user.id):
            path = await run_in_threadpool(_draw_page, kind, sha, original, page, size)
    return FileResponse(
        path,
        media_type="image/webp",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=604800"},
    )


def _page_file(db: Session, user_id: uuid.UUID, source_id: uuid.UUID) -> tuple[str, str, Any]:
    source = owned(db, Source, source_id, user_id)
    found = source.kind, render_key(source.user_id, source.sha256), blob_path(source.storage_key)
    db.close()  # drawing can take a few seconds: no database connection is held meanwhile
    return found


def _draw_page(kind: str, sha: str, original: Any, page: int, size: pages.Size) -> Any:
    try:
        return pages.image(kind, sha, original, page, size)
    except pages.PageFailure as exc:
        status, message = PAGE_ERRORS.get(exc.code, (422, "This page could not be drawn."))
        raise ApiError(status, exc.code, message) from exc


@router.post("/sources/{source_id}/reprocess", status_code=202, response_model=SourceOut)
def reprocess(source_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    """Extract again (new parser version, transient failure). Earlier sections are kept for existing citations."""
    if replay := replay_if_seen(db, ctx, None):
        return replay
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    svc.reprocess(db, ctx.user.id, source, ctx.request_id)
    return commit_with_response(db, ctx, None, 202, svc.source_view(db, source))


@router.get("/sections/{section_id}", response_model=SectionOut)
def get_section(
    section_id: uuid.UUID, ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)
) -> dict[str, Any]:
    section = owned(db, SourceSection, section_id, ctx.user.id)
    source = db.get(Source, section.source_id)
    if source is None or source.deleted_at is not None:
        raise ApiError(404, "not_found", "Section not found.")
    return svc.section_view(section)


@router.patch("/sources/{source_id}", response_model=SourceOut)
def update_source(
    source_id: uuid.UUID, payload: SourcePatch, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """File a material under a category (lecture material, my notes, exercises, past papers, other)."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    source = owned(db, Source, source_id, ctx.user.id, for_update=True)
    old = source.category
    source.category = payload.category
    db.flush()
    learning_event(
        db,
        user_id=ctx.user.id,
        entity_type="source",
        entity_id=source.id,
        event_type="source.categorised",
        payload={"from": old, "to": payload.category},
        request_id=ctx.request_id,
    )
    return commit_with_response(db, ctx, payload, 200, svc.source_view(db, source))
