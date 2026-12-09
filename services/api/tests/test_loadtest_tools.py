"""The load-test tools (tools/loadtest/, capacity test plan 2026-12-09): the fake provider must give answers
RecallSpring's own grading accepts, the seed script must refuse a real server, and run.sh must refuse any address
but this computer."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from recallspring_api.ai.openai_compat import OpenAICompatibleProvider
from recallspring_api.ai.provider import SourceExcerpt
from recallspring_api.ai.tasks import build_evaluation_request, validate_assessment

TOOLS = Path(__file__).resolve().parents[3] / "tools" / "loadtest"
sys.path.insert(0, str(TOOLS))

import fake_provider  # noqa: E402 - from tools/loadtest
import seed  # noqa: E402 - from tools/loadtest


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("FAKE_MIN_SECONDS", "0")
    monkeypatch.setenv("FAKE_MAX_SECONDS", "0")
    server = ThreadingHTTPServer(("127.0.0.1", 0), fake_provider.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


def test_the_fake_provider_grades_in_a_way_recallspring_accepts(fake: str) -> None:
    provider = OpenAICompatibleProvider(
        "openai_compatible",
        fake,
        "loadtest-fake",
        "loadtest-not-a-key",
        timeout=10,
        max_output=2000,
        allow_private=True,
    )
    section = SourceExcerpt(section_id=str(uuid.uuid4()), citation_label="Material, 1", text="Synthetic text.")
    request = build_evaluation_request(
        model="loadtest-fake",
        question_prompt="Explain it.",
        bloom_level=2,
        expected_points=["names it"],
        answer_text="An answer.",
        answer_mode="closed_notes",
        sources=[section],
    )
    result = asyncio.run(provider.generate_structured(request))
    assessment, flags = validate_assessment(result.data, uuid.uuid4(), [section.section_id])
    assert assessment["status"] == "provisional" and assessment["grade"] == 2 and flags == []
    assert "synthetic" in assessment["feedback"]  # never mistaken for a real grade


def test_any_other_schema_gets_the_smallest_fitting_json() -> None:
    schema = {
        "type": "object",
        "properties": {
            "items": {"type": "array", "minItems": 2, "items": {"$ref": "#/$defs/item"}},
            "level": {"type": ["integer", "null"], "minimum": 1},
            "kind": {"enum": ["a", "b"]},
        },
        "$defs": {"item": {"type": "object", "properties": {"id": {"type": "string", "format": "uuid"}}}},
    }
    value = fake_provider.instance(schema)
    assert value["level"] == 1 and value["kind"] == "a" and len(value["items"]) == 2
    assert all(uuid.UUID(i["id"]) for i in value["items"])
    assert fake_provider.answer({"messages": []}) == "OK"  # a connection check without a schema


def test_the_uploaders_pdf_is_a_real_pdf_with_text() -> None:
    import io

    from pypdf import PdfReader

    pdf = seed.sample_pdf(pages=3)
    reader = PdfReader(io.BytesIO(pdf + b"%" + uuid.uuid4().hex.encode() + b"\n"))  # as the uploader sends it
    assert len(reader.pages) == 3
    assert "Synthetic course material" in reader.pages[1].extract_text()
    assert seed.sample_pdf(pages=3) == pdf  # the same file for every run


def test_the_seed_text_is_the_same_every_time_and_ids_are_found() -> None:
    text, headings = seed.text_for(7)
    assert seed.text_for(7) == (text, headings) and len(headings) == 5
    assert all(f"## {h}" in text for h in headings)
    reply: Any = {"concepts": [{"id": "a", "term": "x"}, {"id": "b", "term": "y"}], "course": {"id": "c"}}
    assert seed.ids_of(reply, "term") == ["a", "b"]


def test_the_seed_script_refuses_a_real_server(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    monkeypatch.delenv("RS_LOADTEST", raising=False)
    with pytest.raises(SystemExit, match="RS_LOADTEST=1"):
        seed.guard()
    monkeypatch.setenv("RS_LOADTEST", "1")
    monkeypatch.setattr(settings, "remote_url", "https://study.example.org")
    with pytest.raises(SystemExit, match="public address"):
        seed.guard()
    monkeypatch.setattr(settings, "remote_url", None)
    seed.guard()  # the test instance: allowed


def _bash() -> str | None:
    """A real bash (Git Bash on Windows), not the WSL launcher in System32."""
    for candidate in (shutil.which("bash"), r"C:\Program Files\Gitinash.exe"):
        if candidate and "system32" not in candidate.lower() and Path(candidate).exists():
            return candidate
    return None


@pytest.mark.skipif(_bash() is None, reason="needs bash")
@pytest.mark.parametrize("api", ["https://study.example.org", "http://10.0.0.5:4418", "http://127.0.0.1:4318"])
def test_run_refuses_anything_but_the_test_instance_here(api: str, tmp_path: Path) -> None:
    accounts = tmp_path / "accounts.json"
    accounts.write_text("[]", encoding="utf-8")
    env = {**os.environ, "LOADTEST_API": api, "LOADTEST_ACCOUNTS": str(accounts)}
    r = subprocess.run(
        [str(_bash()), (TOOLS / "run.sh").as_posix(), "load"], env=env, capture_output=True, text=True, timeout=30
    )
    assert r.returncode == 1 and "refused" in r.stderr
