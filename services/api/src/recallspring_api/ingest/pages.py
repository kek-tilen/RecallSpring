"""A file's pages and slides as images for the web app (docs/06 → Original view, 2026-11-30).

PDF pages come from the stored original. Word, PowerPoint and OpenDocument pages come from the PDF LibreOffice
makes (renderer.py): the worker converts the file right after upload and counts its pages (prepare). Without
LibreOffice there are no pages for these files and the web app says so; the text is always there.

Each page is drawn once per size by PDFium in the isolated process (visuals.py), on first view, and kept as WebP
under storage_dir/renders/<sha[:2]>/<sha>.pages-<version>/, next to the render cache. Page images are never in
backups: they can always be drawn again from the original.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..config import get_settings
from . import renderer, visuals

PAGES_VERSION = "p1"  # bump when the drawing changes; old images are then drawn again
SIZES = {"screen": "web-screen", "large": "web-large"}
Size = Literal["screen", "large"]
SHOWN_KINDS = {"pdf", *renderer.RENDERABLE}
SLIDE_KINDS = {"pptx", "odp"}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
# At most two pages are drawn at once per API process: a long deck scrolled quickly must not start dozens of
# processes. Further requests wait their turn (the web app asks for a few pages ahead only).
_DRAWING = threading.BoundedSemaphore(2)

State = Literal["ready", "preparing", "unavailable", "failed", "none"]


@dataclass
class PagesInfo:
    state: State
    label: Literal["page", "slide"]
    count: int | None = None
    reason: str | None = None  # renderer_unavailable | render_timeout | render_failed | pdf_encrypted | ...

    def as_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "label": self.label,
            "count": self.count,
            "reason": self.reason,
            "version": PAGES_VERSION,
        }


class PageFailure(Exception):
    def __init__(self, code: str, count: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.count = count


def label_for(kind: str) -> Literal["page", "slide"]:
    return "slide" if kind in SLIDE_KINDS else "page"


def pages_dir(sha256: str) -> Path:
    if not _HEX64.match(sha256):
        raise ValueError("invalid digest")
    return get_settings().storage_dir / "renders" / sha256[:2] / f"{sha256}.pages-{PAGES_VERSION}"


def _meta_path(sha256: str) -> Path:
    return pages_dir(sha256) / "meta.json"


def read_meta(sha256: str) -> dict[str, object]:
    try:
        data = json.loads(_meta_path(sha256).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.partial")
    partial.write_bytes(data)
    os.replace(partial, path)


def _write_meta(sha256: str, meta: dict[str, object]) -> None:
    _write_atomic(_meta_path(sha256), json.dumps(meta).encode())


def info(kind: str, sha256: str, page_count: int | None, parse_state: str) -> PagesInfo:
    """What the web app can show for a file, without drawing anything."""
    label = label_for(kind)
    if kind not in SHOWN_KINDS:
        return PagesInfo("none", label)
    if kind == "pdf":
        if page_count:
            return PagesInfo("ready", label, page_count)
        if parse_state in ("pending", "processing"):
            return PagesInfo("preparing", label)
        return PagesInfo("failed", label, reason="pdf_unreadable")
    meta = read_meta(sha256)
    if isinstance(meta.get("count"), int):
        return PagesInfo("ready", label, int(meta["count"]))  # type: ignore[arg-type]
    if isinstance(meta.get("error"), str):
        return PagesInfo("failed", label, reason=str(meta["error"]))
    if not renderer.cached_pdf(sha256).is_file() and not renderer.available():
        return PagesInfo("unavailable", label, reason="renderer_unavailable")
    return PagesInfo("preparing", label)


def _draw(pdf: Path, page: int, size: Size) -> tuple[bytes, int]:
    settings = get_settings()
    with _DRAWING:
        result = visuals.run(
            SIZES[size],
            pdf,
            page,
            0,
            isolation=settings.extraction_isolation,
            timeout=settings.extraction_timeout_seconds,
        )
    if result.error:
        raise PageFailure(result.error, result.count or None)
    if not result.images:
        raise PageFailure("too_large" if result.skipped else "render_failed", result.count or None)
    return result.images[0].data, result.count


def prepare(kind: str, sha256: str, original: Path) -> dict[str, object]:
    """Worker: convert an Office or OpenDocument file to PDF, count its pages and draw the first one. Never raises;
    the outcome is kept in meta.json for info()."""
    if kind not in renderer.RENDERABLE or isinstance(read_meta(sha256).get("count"), int):
        return read_meta(sha256)
    try:
        pdf = renderer.to_pdf(original, sha256, kind)
    except renderer.RenderFailure as exc:
        if exc.code == "renderer_unavailable":
            return {}  # nothing to remember: installing LibreOffice later makes the pages appear
        meta: dict[str, object] = {"error": exc.code}
        _write_meta(sha256, meta)
        return meta
    try:
        data, count = _draw(pdf, 1, "screen")
    except (PageFailure, visuals.VisualFailure) as exc:
        meta = {"error": exc.code}
    else:
        _write_atomic(pages_dir(sha256) / "1-screen.webp", data)
        meta = {"count": count}
    _write_meta(sha256, meta)
    return meta


def drawn(sha256: str, page: int, size: Size) -> Path | None:
    """The page's WebP when it was drawn before (no drawing slot needed), else None."""
    target = pages_dir(sha256) / f"{page}-{size}.webp"
    return target if target.is_file() else None


def image(kind: str, sha256: str, original: Path, page: int, size: Size) -> Path:
    """The WebP of one page, drawn on first request. Raises PageFailure."""
    target = pages_dir(sha256) / f"{page}-{size}.webp"
    if target.is_file():
        return target
    if kind == "pdf":
        pdf = original
    elif kind in renderer.RENDERABLE:
        pdf = renderer.cached_pdf(sha256)
        if not pdf.is_file():
            raise PageFailure("pages_not_ready")
    else:
        raise PageFailure("no_pages")
    if not pdf.is_file():
        raise PageFailure("original_missing")
    try:
        data, _count = _draw(pdf, page, size)
    except visuals.VisualFailure as exc:
        raise PageFailure(exc.code) from exc
    _write_atomic(target, data)
    return target
