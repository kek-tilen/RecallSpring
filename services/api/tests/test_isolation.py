"""One learner never reaches another's records (2026-12-08): every operation of the API, read from its OpenAPI
description, is called by learner B with learner A's ids (in the path, the query and the body), through the web
session and, for the connector routes (which the MCP tools call), a connector token. B must never see A's content,
on a route about one of A's records B must be told it does not exist (404; 403 on the operator's server pages, 401
on the transcriber's own routes), and A's view of their own records must be exactly the same afterwards.

A has one of every kind of record (an audio, image and PDF file, a ChatGPT and an Anki import, an export, ...). The
test checks that the ids are real (A reads every GET route with them first) and that B's calls pass validation (a
422 fails it: ownership was never reached), and it fails when the API gains a kind of id this world does not have
yet, so a new route is covered from the start rather than forgotten.
"""

from __future__ import annotations

import io
import json
import re
import uuid
import zipfile
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recallspring_api import clock
from recallspring_api.db import new_session
from recallspring_api.ingest.jobs import run_pending
from recallspring_api.main import create_app
from recallspring_api.models import (
    AccountNotice,
    AiConversation,
    AiGradingConnection,
    AiGradingModel,
    AuditEvent,
    CheatSheetItem,
    Invitation,
    InvitationRequest,
    OAuthClient,
    OAuthGrant,
    Passkey,
    SignInLink,
    TranscriberNode,
    Transcription,
    TranscriptionPiece,
    User,
)

from .anki_decks import apkg
from .conftest import PASSWORD, Api, ConnectorApi, FrozenClock, make_user
from .office import PNG_1PX
from .pdfs import make_pdf
from .test_answer_timing import mcq
from .test_audio import MP3, VTT
from .test_focus import block
from .test_imports import T0, _chain, _msg

SECRET = "Zebrafish7Q"  # in A's titles and texts; B must never read it
NOT_IDS = {"client", "key", "position", "page"}  # path parts that name no record
ID_FIELDS = re.compile(r"(^|_)ids?$")
PATTERN_TRIES = ("A", "a", "en", "x1", "1", "ab", "#336699", "codex")  # a value that fits a field's pattern
CHAT_KEY = "conv-secret"
FIELD_VALUES = {"provider": "anthropic_api"}  # free-text fields the server checks against a list
# Routes about one kind of a record: the path's id is A's record of that kind (an audio source, not the text one).
RECORD_FOR = (
    (r"/sources/\{source_id\}/(audio|waveform|chapters|playback|transcript|transcription)", "source_id", "audio_id"),
    (r"/sources/\{source_id\}/image", "source_id", "image_id"),
    (r"/sources/\{source_id\}/(pages|visual)", "source_id", "pdf_id"),
    (r"/imports/chatgpt/", "import_id", "chatgpt_import_id"),
    (r"/warm-up", "target_id", "exam_target_id"),
    (r"/focus-sessions/", "session_id", "focus_session_id"),
    (r"/ai/chatgpt/folders/", "folder_id", "chat_folder_id"),
)


# ---------------------------------------------------------------- A's world


def _ok(r: Any, *codes: int) -> Any:
    assert r.status_code in (codes or (200, 201, 202)), r.text
    return r.json()


def _only(model: Any) -> str:
    """The one row of a kind (only A has records when the world is built)."""
    with new_session() as db:
        rows = db.scalars(select(model.id)).all()
    assert len(rows) == 1, (model.__name__, len(rows))
    return str(rows[0])


def _id(body: Any, *names: str) -> str:
    """The id in an answer, under the first of ``names`` (or ``id``) it has."""
    for name in (*names, "id"):
        if isinstance(body, dict) and isinstance(body.get(name), str):
            return body[name]
        if isinstance(body, dict) and isinstance(body.get(name), dict) and "id" in body[name]:
            return body[name]["id"]
        if isinstance(body, dict) and isinstance(body.get(name), list) and body[name]:
            first = body[name][0]
            return first if isinstance(first, str) else first["id"]
    raise AssertionError(f"no id among {names} in {json.dumps(body)[:400]}")


def _world(a: Api, a_conn: ConnectorApi, tmp_path: Any, frozen: FrozenClock) -> dict[str, str]:
    """One record of every kind, all A's, with SECRET in every text A wrote."""
    ids = a.course_with_question()
    course, concept, question, source = ids["course_id"], ids["concept_id"], ids["question_id"], ids["source_id"]
    _ok(a.patch(f"/courses/{course}", {"title": f"Biology {SECRET}"}))
    w: dict[str, str] = {
        "course_id": course,
        "concept_id": concept,
        "question_id": question,
        "source_id": source,
        "section_id": ids["section_ids"][0],
    }
    attempt = _ok(
        a_conn.post(
            "/attempts",
            {
                "question_id": question,
                "client_request_id": str(uuid.uuid4()),
                "answer_text": f"Glycolysis {SECRET} in the cytoplasm.",
                "captured_via": "answer_form",
            },
        )
    )
    w["attempt_id"] = attempt["attempt_id"]
    graded = _ok(
        a_conn.post(
            f"/attempts/{attempt['attempt_id']}/assessments",
            {
                "status": "final",
                "grade": 3,
                "confidence": "high",
                "feedback": f"Correct {SECRET}.",
                "evidence_refs": ids["section_ids"][:1],
                "model_name": "test-model",
            },
        )
    )
    w["assessment_id"] = _id(graded, "assessment_id", "assessment")
    note = _ok(
        a.post(
            "/notes",
            {
                "course_id": course,
                "title": f"Note {SECRET}",
                "body": f"Body {SECRET}",
                "client_note_id": str(uuid.uuid4()),
            },
        )
    )
    w["note_id"] = _id(note, "note")
    version = _ok(
        a.post(
            f"/concepts/{concept}/explanation/versions",
            {"text": f"Explained {SECRET}", "client_request_id": str(uuid.uuid4())},
        )
    )
    w["version_id"] = _id(version, "version_id", "version", "versions")
    target = _ok(
        a_conn.post(
            "/targets",
            {
                "course_id": course,
                "kind": "kolokvij",
                "name": f"Midterm {SECRET}",
                "due_date": "2026-12-20",
                "scope_description": "All",
            },
        )
    )
    w["target_id"] = target["id"]
    sheet = _ok(
        a_conn.post(
            f"/targets/{target['id']}/cheat-sheet/items",
            {
                "items": [
                    {
                        "kind": "point",
                        "concept_id": concept,
                        "text": f"Point {SECRET}",
                        "evidence_refs": ids["section_ids"][:1],
                    }
                ],
                "model_name": "test-model",
            },
        )
    )
    assert sheet["saved"] == 1
    w["item_id"] = _only(CheatSheetItem)
    quiz = _ok(
        a_conn.post("/quizzes", {"course_id": course, "title": f"Sim {SECRET}", "items": [mcq(concept), mcq(concept)]})
    )
    w["quiz_id"] = _id(quiz, "quiz_id")
    facts = _ok(
        a_conn.post(
            "/facts",
            {
                "course_id": course,
                "facts": [
                    {"prompt": f"What is {SECRET}?", "answer": "A marker", "source_refs": ids["section_ids"][:1]}
                ],
            },
        )
    )
    w["fact_id"] = _id(facts, "created")
    answer = _ok(a_conn.post(f"/facts/{w['fact_id']}/answers", {"text": f"A {SECRET} marker"}))
    w["answer_id"] = _id(answer, "answer_id", "answer")
    w["session_id"] = _ok(a_conn.post("/study-sessions", {"course_id": course, "mode": "new_learning"}))["id"]
    focus = _ok(a.post("/focus-sessions", block(course_id=course)))
    w["focus_session_id"] = focus["id"]
    w["folder_id"] = _ok(a.post("/folders", {"course_id": course, "name": f"Folder {SECRET}"}))["id"]
    w["group_id"] = _ok(a.post("/groups", {"kind": "interest", "name": f"Group {SECRET}"}))["id"]
    a.confirm()  # making an export and downloading it need it
    w["export_id"] = _id(_ok(a.post("/exports", {"notes": True, "material": False, "answers": False})), "current")
    second = _ok(a.paste(course, f"# Week 2\n\nMore {SECRET} text.\n", title=f"Week 2 {SECRET}"))
    run_pending()
    w["proposal_id"] = _ok(
        a_conn.post("/proposals", {"kind": "move_files", "ids": [source, second["id"]], "folder": "Lectures / Week 3"})
    )["id"]
    frozen.advance(days=30)  # the graded concept is due for review
    w["run_id"] = _id(_ok(a.post("/reviews/runs", {"course_id": course})), "run")
    w["import_id"] = _ok(
        a.client.post(
            "/api/v1/imports/anki",
            files={"file": ("deck.apkg", apkg(tmp_path).read_bytes(), "application/octet-stream")},
            headers=a.headers(),
        )
    )["id"]
    w["token_id"] = _ok(a.post("/settings/connector/tokens", {"label": f"Token {SECRET}"}))["id"]
    w["exam_target_id"] = _ok(
        a_conn.post(
            "/targets",
            {
                "course_id": course,
                "kind": "izpit",
                "name": f"Exam {SECRET}",
                "due_date": clock.now().date().isoformat(),
                "scope_description": "All",
            },
        )
    )["id"]  # today is its exam day, so its warm-up can be read
    audio = _ok(a.upload(course, f"Lecture {SECRET}.mp3", MP3 + uuid.uuid4().bytes))
    w["audio_id"] = audio["id"]
    _ok(a.put(f"/sources/{audio['id']}/playback", {"position_seconds": 0, "speed": 1, "duration_seconds": 720}))
    vtt = _ok(a.upload(course, f"Lecture {SECRET}.vtt", VTT.replace(b"Welcome", SECRET.encode())))
    w["image_id"] = _ok(a.upload(course, f"Board {SECRET}.png", PNG_1PX))["id"]
    w["pdf_id"] = _ok(a.upload(course, f"Slides {SECRET}.pdf", make_pdf([f"Slide {SECRET}"])))["id"]
    run_pending()
    _ok(a.put(f"/sources/{audio['id']}/transcript", {"transcript_source_id": vtt["id"]}))
    chat = {
        "id": CHAT_KEY,
        "title": f"Chat {SECRET}",
        "create_time": T0,
        "update_time": T0 + 60,
        "mapping": _chain([("r", None), ("q", _msg("q", "user", f"What is {SECRET}?", T0))]),
        "current_node": "q",
    }
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.writestr("conversations.json", json.dumps([chat]))
    w["chatgpt_import_id"] = _ok(
        a.client.post(
            "/api/v1/imports/chatgpt",
            files={"file": ("chatgpt-export.zip", zipped.getvalue(), "application/zip")},
            headers=a.headers(),
        )
    )["id"]
    w["chat_folder_id"] = _id(_ok(a.post("/ai/chatgpt/folders", {"name": f"Chats {SECRET}"})), "folders")
    asked = {"scope": "course", "course_name": f"Biology {SECRET}", "note": f"Week 5 {SECRET}"}
    w["restore_request_id"] = _ok(a.post("/settings/restore-requests", asked))["open"]["id"]

    with new_session() as db:
        user = db.scalar(select(User).where(User.username == "alice"))
        assert user is not None
        w["user_id"] = str(user.id)
        conversation = AiConversation(user_id=user.id, provider="chatgpt", title=f"Chat {SECRET}")
        passkey = Passkey(
            user_id=user.id, credential_id=uuid.uuid4().bytes, public_key=b"k", name=f"Key {SECRET}", rp_id="localhost"
        )
        connection = AiGradingConnection(
            user_id=user.id, provider="openai_compatible", base_url="https://api.example.org/v1", state="working"
        )
        link = SignInLink(user_id=user.id, code_sha256="0" * 64, expires_at=clock.now() + timedelta(days=1))
        db.add(link)
        db.flush()
        notice = AccountNotice(user_id=user.id, kind="sign_in_link", link_id=link.id, checked="in_person")
        db.add_all([conversation, passkey, connection, notice])
        db.flush()
        model = AiGradingModel(
            user_id=user.id,
            connection_id=connection.id,
            model=f"m-{SECRET}",
            price_in_per_mtok=0.1,
            price_out_per_mtok=0.3,
        )
        transcription = Transcription(source_id=uuid.UUID(w["audio_id"]), user_id=user.id)
        client = OAuthClient(
            client_id=f"rsoc_{uuid.uuid4().hex}",
            kind="registered",
            client_name="Claude",
            redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        )
        db.add_all([model, transcription, client])
        db.flush()
        piece = TranscriptionPiece(
            user_id=user.id,
            transcription_id=transcription.id,
            seq=0,
            start=0,
            end=10,
            keep_from=0,
            keep_to=10,
            day=clock.now().date(),
        )
        grant = OAuthGrant(
            user_id=user.id,
            client_row_id=client.id,
            assistant="claude",
            client_name="Claude",
            return_host="claude.ai",
            resource="https://study.example.org/mcp",
            scope="connector",
        )
        invitation = Invitation(
            code_sha256=uuid.uuid4().hex * 2,
            note=f"For {SECRET}",
            created_by=user.id,
            expires_at=clock.now() + timedelta(days=7),
        )
        node = TranscriberNode(
            name=f"GPU {SECRET}", token_hash=uuid.uuid4().hex * 2, token_hint="rst_abcd", created_by=user.id
        )
        invitation_request = InvitationRequest(email="synthetic-applicant@example.org")
        db.add_all([piece, grant, invitation, invitation_request, node])
        db.commit()
        w.update(
            conversation_id=str(conversation.id),
            passkey_id=str(passkey.id),
            notice_id=str(notice.id),
            connection_id=str(connection.id),
            model_id=str(model.id),
            transcription_id=str(transcription.id),
            piece_id=str(piece.id),
            grant_id=str(grant.id),
            client_row_id=str(client.id),  # an app that signs in (OG6): only the operator sees or blocks it
            invitation_id=str(invitation.id),
            invitation_request_id=str(invitation_request.id),
            node_id=str(node.id),
        )
    return w


# ---------------------------------------------------------------- calling every operation


def _operations() -> list[tuple[str, str, dict[str, Any]]]:
    spec = create_app().openapi()
    out = []
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            out.append((method.upper(), path, op))
    return out


def _id_for(name: str, w: dict[str, str]) -> str | None:
    """A's record for a path or field name: ``source_id`` -> A's source; ``id`` alone has no kind."""
    aliases = {"session_id": "session_id", "folder_id": "folder_id", "parent_id": "folder_id"}
    key = aliases.get(name, name)
    if key.endswith("_ids"):
        key = key[:-1]
    return w.get(key)


def _path(path: str, w: dict[str, str]) -> str:
    def fill(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in NOT_IDS:
            return {"client": "codex", "key": CHAT_KEY, "position": "0", "page": "1"}[name]
        for pattern, field, record in RECORD_FOR:
            if name == field and re.search(pattern, path):
                return w[record]
        return _id_for(name, w) or str(uuid.uuid4())

    return re.sub(r"{(\w+)}", fill, path)


def _schema(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    return schema


def _value(spec: dict[str, Any], name: str, schema: dict[str, Any], w: dict[str, str], depth: int = 0) -> Any:
    """A plausible value that passes validation where it can, with A's ids wherever a field names a record."""
    schema = _schema(spec, schema)
    if depth > 8:
        return None
    for choice in ("anyOf", "oneOf"):
        if choice in schema:
            options = [s for s in schema[choice] if _schema(spec, s).get("type") != "null"]
            return _value(spec, name, options[0], w, depth) if options else None
    if name in FIELD_VALUES:
        return FIELD_VALUES[name]
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {k: _value(spec, k, v, w, depth + 1) for k, v in props.items()}
    if kind == "array":
        item = _value(spec, name, schema.get("items", {}), w, depth + 1)
        return [item] * max(1, schema.get("minItems", 1))
    if kind == "integer":
        return max(schema.get("minimum", 1), 1) if schema.get("maximum", 2) >= 1 else schema.get("minimum", 0)
    if kind == "number":
        return max(schema.get("minimum", 1), 1)
    if kind == "boolean":
        return True
    if kind == "string":
        if ID_FIELDS.search(name) or schema.get("format") == "uuid":
            return _id_for(name, w) or w["course_id"]
        if schema.get("format") == "date":
            return "2026-12-20"
        if schema.get("format") == "date-time":
            return "2026-11-19T16:00:00+00:00"
        if "url" in name:
            return "https://res.services.ai.azure.com/anthropic"  # fits every provider's address check
        if "pattern" in schema:
            return next((c for c in PATTERN_TRIES if re.fullmatch(schema["pattern"], c)), "x")
        return "x" * max(1, schema.get("minLength", 1))
    return None


def _body(spec: dict[str, Any], op: dict[str, Any], w: dict[str, str]) -> tuple[str | None, Any]:
    content = op.get("requestBody", {}).get("content", {})
    if "application/json" in content:
        return "json", _value(spec, "body", content["application/json"]["schema"], w)
    if content:
        return "form", None
    return None, None


def _query(spec: dict[str, Any], op: dict[str, Any], w: dict[str, str]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    for p in op.get("parameters", []):
        if p.get("in") != "query":
            continue
        name = p["name"]
        if name in ("q", "query", "search"):
            params[name] = SECRET
        elif name == "page":
            params[name] = 1
        elif ID_FIELDS.search(name):
            params[name] = _id_for(name, w) or w["course_id"]
        elif p.get("required"):
            params[name] = _value(spec, name, p.get("schema", {}), w)
    return params


# Calls that end B's own session or account, or are B's own by design (not about A's records).
SKIP = {
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/password"),
    ("POST", "/api/v1/account/delete"),
    ("POST", "/api/v1/auth/sessions/revoke-others"),
}


def _refusal(path: str) -> int:
    """What B gets on a route about one of A's records."""
    if path.startswith(("/api/v1/server/", "/api/v1/transcriber/nodes")):
        return 403  # the operator's (A's) server pages; B is not the operator
    if path.startswith("/api/v1/transcriber/"):
        return 401  # a transcriber's own token, never a learner's session
    return 404


def _call(
    client: TestClient,
    headers: dict[str, str],
    method: str,
    url: str,
    kind: str | None,
    body: Any,
    query: dict[str, Any],
) -> Any:
    if kind == "json":
        return client.request(method, url, json=body, params=query, headers=headers)
    if kind == "form":
        return client.request(method, url, data={}, params=query, headers=headers)
    return client.request(method, url, params=query, headers=headers)


def _a_view(a: Api, a_conn: ConnectorApi, w: dict[str, str]) -> dict[str, str]:
    """Everything A can read: every GET without a body, with A's own ids."""
    spec = create_app().openapi()
    seen: dict[str, str] = {}
    for method, path, op in _operations():
        if method != "GET" or not path.startswith("/api/v1/") or path.startswith("/api/v1/transcriber/"):
            continue
        url = _path(path, w)
        connector = path.startswith("/api/v1/connector/")
        client = a_conn.client if connector else a.client
        headers = a_conn.auth if connector else {}
        r = client.get(url, params=_query(spec, op, w), headers=headers)
        seen[f"{method} {path}"] = f"{r.status_code} " + re.sub(r'"request_id":"[^"]*"', "", r.text)
    return seen


# ---------------------------------------------------------------- the test


@pytest.fixture
def two(client: TestClient, frozen: FrozenClock) -> tuple[Api, ConnectorApi, Api, ConnectorApi]:
    make_user("alice")
    make_user("bob")
    a = Api(client)
    _ok(a.login("alice"))
    a_token = _ok(a.post("/settings/connector/tokens", {"label": "Codex"}))["token"]
    b_client = TestClient(create_app())
    b = Api(b_client)
    assert b.login("bob", PASSWORD).status_code == 200
    b_token = _ok(b.post("/settings/connector/tokens", {"label": "Codex"}))["token"]
    return a, ConnectorApi(TestClient(create_app()), a_token), b, ConnectorApi(TestClient(create_app()), b_token)


def test_no_learner_reaches_another_learners_records(two: Any, tmp_path: Any, frozen: FrozenClock) -> None:
    a, a_conn, b, b_conn = two
    w = _world(a, a_conn, tmp_path, frozen)
    spec = create_app().openapi()

    # Every kind of id in the API is in A's world (a new kind fails here until it is added above).
    kinds = {name for _, path, _ in _operations() for name in re.findall(r"{(\w+)}", path)} - NOT_IDS
    assert kinds - set(w) == set(), "add a record of this kind to _world()"

    a.confirm()
    first = _a_view(a, a_conn, w)
    before = _a_view(a, a_conn, w)
    volatile = {k for k in before if before[k] != first[k]}  # A's own reads change these (usage counters, History)
    unreadable = sorted(k for k, v in before.items() if "{" in k and not v.startswith(("200", "201")))
    assert unreadable == [], unreadable  # every id is real: A reads each route with it
    _ok(b.post("/auth/confirm", {"password": PASSWORD}))  # B may remove passkeys now: only ownership can stop it

    leaks: list[str] = []
    unexpected: list[str] = []
    for method, path, op in _operations():
        if (method, path) in SKIP or not path.startswith("/api/v1/"):
            continue
        connector = path.startswith("/api/v1/connector/")
        client = b_conn.client if connector else b.client
        headers = {**b_conn.auth, "Idempotency-Key": str(uuid.uuid4())} if connector else b.headers()
        kind, body = _body(spec, op, w)
        r = _call(client, headers, method, _path(path, w), kind, body, _query(spec, op, w))
        if SECRET in r.text:
            at = r.text.index(SECRET)
            leaks.append(f"{method} {path} -> {r.status_code}: ...{r.text[max(0, at - 160) : at + 40]}")
        if not set(re.findall(r"{(\w+)}", path)) <= NOT_IDS and r.status_code != _refusal(path):
            unexpected.append(f"{method} {path} -> {r.status_code} {r.text[:300]}")
    assert leaks == [], "\n".join(leaks)
    # On a route about one of A's records B is told it does not exist: not a success, and not a 422 (that would
    # mean validation stopped the call before ownership was ever checked, so the sweep proved nothing there).
    assert unexpected == [], "\n".join(unexpected)

    a.confirm()
    after = _a_view(a, a_conn, w)
    # The operator's account list and restore requests show B too (B was active meanwhile): not A's records. The
    # dashboard's recent activity is A's History, where A's own export downloads above are listed.
    volatile |= {"GET /api/v1/server/accounts", "GET /api/v1/server", "GET /api/v1/server/restore-requests"}
    volatile |= {"GET /api/v1/dashboard", "GET /api/v1/history"}
    changed = sorted(k for k in before if k not in volatile and before[k] != after.get(k))
    mine = [i for i in _ok(a.get("/server/restore-requests"))["items"] if i["id"] == w["restore_request_id"]]
    assert [(i["status"], i["note"]) for i in mine] == [("sent", f"Week 5 {SECRET}")]  # A's request untouched
    assert changed == [], changed  # nothing B sent changed anything A sees
    with new_session() as db:
        alice = db.scalar(select(User).where(User.username == "alice"))
        assert alice is not None and alice.deleted_at is None and alice.suspended_at is None
        assert (
            db.scalar(
                select(AuditEvent).where(
                    AuditEvent.actor_id != alice.id, AuditEvent.target_id == uuid.UUID(w["course_id"])
                )
            )
            is None
        )
