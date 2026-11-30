"""A file's pages and slides as images in the web app (docs/06 → Original view, 2026-11-30)."""

from __future__ import annotations

import io
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from recallspring_api.ingest import pages, renderer
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app

from .conftest import Api, make_user
from .office import docx, para, pptx, shape
from .pdfs import make_pdf


def course(api: Api) -> str:
    return api.post("/courses", {"title": f"Statistika {uuid.uuid4().hex[:6]}"}).json()["id"]


def upload(api: Api, filename: str, content: bytes, *, process: bool = True) -> dict[str, Any]:
    created = api.upload(course(api), filename, content)
    assert created.status_code == 201, created.json()
    if process:
        run_pending()
    return api.get(f"/sources/{created.json()['id']}").json()


def webp_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as img:
        assert img.format == "WEBP"
        return img.size


def fake_libreoffice(monkeypatch: pytest.MonkeyPatch, calls: list[str], pdf_pages: list[str]) -> None:
    def fake_convert(soffice: str, source: Path, kind: str, workdir: Path, timeout: int) -> Path:
        calls.append(kind)
        out = workdir / "out"
        out.mkdir()
        (out / "document.pdf").write_bytes(make_pdf(pdf_pages))
        return out / "document.pdf"

    monkeypatch.setattr(renderer, "find_soffice", lambda: "soffice")
    monkeypatch.setattr(renderer, "convert", fake_convert)


def test_pdf_pages_are_drawn_on_first_view_and_kept(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    source = upload(owner_api, "predavanje.pdf", make_pdf(["Uvod", "Hash funkcije", "Povzetek"]))
    info = owner_api.get(f"/sources/{source['id']}/pages").json()
    assert info == {"state": "ready", "label": "page", "count": 3, "reason": None, "version": pages.PAGES_VERSION}

    r = owner_api.get(f"/sources/{source['id']}/pages/2")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert r.headers["cache-control"] == "private, max-age=604800" and r.headers["x-content-type-options"] == "nosniff"
    assert max(webp_size(r.content)) == 1400
    large = owner_api.get(f"/sources/{source['id']}/pages/2", size="large")
    assert max(webp_size(large.content)) == 2400

    drawn: list[int] = []
    monkeypatch.setattr(pages.visuals, "run", lambda *a, **k: drawn.append(1))
    assert owner_api.get(f"/sources/{source['id']}/pages/2").content == r.content and drawn == []  # kept
    monkeypatch.undo()

    missing = owner_api.get(f"/sources/{source['id']}/pages/4")
    assert missing.status_code == 404 and missing.json()["code"] == "page_out_of_range"
    assert owner_api.get(f"/sources/{source['id']}/pages/0").status_code == 404
    assert owner_api.get(f"/sources/{source['id']}/pages/1", size="huge").status_code == 422


def test_pages_only_for_the_owner(owner_api: Api) -> None:
    source = upload(owner_api, "moje.pdf", make_pdf(["Samo moje"]))
    make_user("drugi")
    with TestClient(create_app()) as other_client:
        other = Api(other_client)
        other.login("drugi")
        assert other.get(f"/sources/{source['id']}/pages").status_code == 404
        assert other.get(f"/sources/{source['id']}/pages/1").status_code == 404


def test_text_files_and_photos_have_no_pages(owner_api: Api) -> None:
    notes = upload(owner_api, "zapiski.md", b"# Zapiski\n\nBesedilo.")
    assert owner_api.get(f"/sources/{notes['id']}/pages").json()["state"] == "none"
    r = owner_api.get(f"/sources/{notes['id']}/pages/1")
    assert r.status_code == 409 and r.json()["code"] == "no_pages"


def test_slides_are_prepared_by_the_worker_after_upload(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    fake_libreoffice(monkeypatch, calls, ["Arhitektura", "Graf"])
    deck = upload(owner_api, "predavanje.pptx", pptx([shape(["Arhitektura"], "title"), shape(["Graf"], "title")]))
    assert calls == ["pptx"]  # converted once, right after upload
    assert pages.read_meta(deck["sha256"]) == {"count": 2}
    assert (pages.pages_dir(deck["sha256"]) / "1-screen.webp").is_file()  # the first slide is ready to show

    info = owner_api.get(f"/sources/{deck['id']}/pages").json()
    assert info["state"] == "ready" and info["label"] == "slide" and info["count"] == 2
    r = owner_api.get(f"/sources/{deck['id']}/pages/2")
    assert r.status_code == 200 and calls == ["pptx"]

    doc = upload(owner_api, "porocilo.docx", docx(para("Poročilo")))
    assert owner_api.get(f"/sources/{doc['id']}/pages").json()["label"] == "page"


def test_without_libreoffice_word_and_powerpoint_say_so(owner_api: Api) -> None:
    assert renderer.available() is False  # RS_OFFICE_RENDERER=off in tests
    deck = upload(owner_api, "brez.pptx", pptx([shape(["Samo besedilo"], "title")]))
    info = owner_api.get(f"/sources/{deck['id']}/pages").json()
    assert info["state"] == "unavailable" and info["reason"] == "renderer_unavailable"
    r = owner_api.get(f"/sources/{deck['id']}/pages/1")
    assert r.status_code == 409 and r.json()["code"] == "pages_not_ready"


def test_a_file_from_before_libreoffice_is_prepared_when_first_viewed(
    owner_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = upload(owner_api, "staro.pptx", pptx([shape(["Prej"], "title")]))  # uploaded without LibreOffice
    calls: list[str] = []
    fake_libreoffice(monkeypatch, calls, ["Prej"])
    first = owner_api.get(f"/sources/{deck['id']}/pages").json()
    assert first["state"] == "preparing" and calls == []
    assert owner_api.get(f"/sources/{deck['id']}/pages").json()["state"] == "preparing"  # queued only once
    assert run_pending() == 1 and calls == ["pptx"]
    assert owner_api.get(f"/sources/{deck['id']}/pages").json() == {
        "state": "ready",
        "label": "slide",
        "count": 1,
        "reason": None,
        "version": pages.PAGES_VERSION,
    }


def test_a_file_libreoffice_cannot_convert_is_remembered(owner_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(soffice: str, source: Path, kind: str, workdir: Path, timeout: int) -> Path:
        raise renderer.RenderFailure("render_failed")

    monkeypatch.setattr(renderer, "find_soffice", lambda: "soffice")
    monkeypatch.setattr(renderer, "convert", failing)
    doc = upload(owner_api, "pokvarjen.docx", docx(para("Besedilo")))
    info = owner_api.get(f"/sources/{doc['id']}/pages").json()
    assert info["state"] == "failed" and info["reason"] == "render_failed"
    assert run_pending() == 0  # nothing queued again


def test_the_text_opens_at_a_page_or_a_cited_section(owner_api: Api) -> None:
    chapters = [f"Poglavje {n}: hash funkcije, podpisi in certifikati." for n in ("ena", "dva", "tri", "stiri")]
    source = upload(owner_api, "poglavja.pdf", make_pdf(chapters))
    assert source["parse_state"] == "ready"
    at_page = owner_api.get(f"/sources/{source['id']}/sections", limit=2, page=3).json()
    assert at_page["offset"] == 2 and [s["page"] for s in at_page["sections"]] == [3, 4]
    section = at_page["sections"][1]["id"]
    at_section = owner_api.get(f"/sources/{source['id']}/sections", limit=3, section=section).json()
    assert at_section["offset"] == 3 and at_section["sections"][0]["id"] == section
    past_end = owner_api.get(f"/sources/{source['id']}/sections", limit=2, page=40).json()
    assert past_end["offset"] == 2
    unknown = owner_api.get(f"/sources/{source['id']}/sections", limit=2, section=str(uuid.uuid4())).json()
    assert unknown["offset"] == 0
