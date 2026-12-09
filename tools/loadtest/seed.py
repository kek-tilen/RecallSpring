"""Synthetic learners for a load test (tools/loadtest/README.md). Runs INSIDE the test instance's api container:

    docker compose -p recallspring-loadtest ... exec -T api python /loadtest/seed.py --learners 100

Refuses to run unless ``RS_LOADTEST=1`` (set only by compose.loadtest.yml) and no public address is configured, so
it cannot add accounts to a server with real learners. For each learner: an account with a random password, a
connector token, one course with a generated text (five sections), five studied concepts and two questions each,
made through the same connector API an assistant uses; optionally grading with the fake provider. Writes the
accounts (synthetic, test-only secrets) to a private JSON file the load generator reads.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

WORDS = [
    "membrane",
    "protein",
    "signal",
    "energy",
    "gradient",
    "channel",
    "enzyme",
    "substrate",
    "pathway",
    "receptor",
    "kinase",
    "cycle",
    "phase",
    "molecule",
    "binding",
    "transport",
    "voltage",
    "current",
    "resistance",
    "circuit",
    "node",
    "network",
    "packet",
    "routing",
    "protocol",
    "layer",
    "frame",
    "buffer",
    "queue",
    "latency",
    "throughput",
    "cache",
    "memory",
    "process",
    "thread",
    "lock",
    "schedule",
    "matrix",
    "vector",
    "basis",
    "eigenvalue",
    "integral",
    "derivative",
    "limit",
    "series",
    "function",
    "domain",
    "range",
    "proof",
    "lemma",
    "theorem",
    "model",
    "sample",
]


RUN = time.strftime("%Y%m%d-%H%M%S")


def text_for(seed: int, sections: int = 5, words: int = 180) -> tuple[str, list[str]]:
    """A deterministic Markdown text with one heading per section, and the headings."""
    rnd = random.Random(seed)
    headings, parts = [], [f"# Synthetic course material {seed}\n"]
    for k in range(1, sections + 1):
        heading = f"Topic {k}: {rnd.choice(WORDS)} and {rnd.choice(WORDS)}"
        headings.append(heading)
        sentences = []
        for _ in range(words // 12):
            sentence = " ".join(rnd.choice(WORDS) for _ in range(12))
            sentences.append(sentence[0].upper() + sentence[1:] + ".")
        parts.append(f"## {heading}\n\n" + " ".join(sentences) + "\n")
    return "\n".join(parts), headings


def ids_of(payload: Any, key: str) -> list[str]:
    """Every ``id`` of a dict that also has ``key``, anywhere in a JSON reply."""
    found: list[str] = []
    if isinstance(payload, dict):
        if "id" in payload and key in payload:
            found.append(str(payload["id"]))
        for value in payload.values():
            found += ids_of(value, key)
    elif isinstance(payload, list):
        for value in payload:
            found += ids_of(value, key)
    return found


class Api:
    def __init__(self, base: str, token: str | None = None, web: httpx.Client | None = None) -> None:
        self.base = base.rstrip("/")
        self.token = token
        self.http = web or httpx.Client(timeout=60)

    def _headers(self) -> dict[str, str]:
        h = {"Idempotency-Key": str(uuid.uuid4())}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        else:
            h["X-CSRF-Token"] = self.http.cookies.get("rs_csrf") or ""
        return h

    def _url(self, path: str) -> str:
        return f"{self.base}/api/v1{'/connector' if self.token else ''}{path}"

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        ok: tuple[int, ...] = (200, 201, 202),
    ) -> Any:
        r = self.http.request(method, self._url(path), json=body, headers=self._headers())
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None


def guard() -> None:
    from recallspring_api.config import get_settings

    if os.environ.get("RS_LOADTEST") != "1":
        sys.exit("Refused: RS_LOADTEST=1 is not set. This script runs only in the load-test instance.")
    if get_settings().remote_url:
        sys.exit("Refused: this server has a public address (RS_REMOTE_URL). Load tests never run on one.")


def make_account(username: str) -> tuple[str, str]:
    """(password, connector token) for a new or reset synthetic account."""
    from sqlalchemy import select

    from recallspring_api.api.settings import issue_token
    from recallspring_api.db import new_session
    from recallspring_api.models import User
    from recallspring_api.security import hash_password
    from recallspring_api.services.events import audit

    password = secrets.token_urlsafe(18)
    with new_session() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(
                username=username,
                password_hash=hash_password(password),
                timezone="Europe/Ljubljana",
            )
            db.add(user)
            db.flush()
            audit(
                db,
                actor_id=user.id,
                action="user.created",
                target_type="user",
                target_id=user.id,
            )
        else:
            user.password_hash = hash_password(password)
        _, token = issue_token(db, user.id, "Load test", "codex")
        db.commit()
    return password, token


def sample_pdf(pages: int = 10, lines: int = 40) -> bytes:
    """A plain text PDF (Helvetica, no images) of synthetic text for the uploader: parsed like any uploaded PDF."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for page in range(pages):
        text, _ = text_for(1000 + page, sections=2, words=lines * 9)
        rows = [w for line in text.splitlines() for w in [line[i : i + 90] for i in range(0, len(line), 90)] if w]
        shown = " ".join("({}) '".format(r.replace("\\", "").replace("(", "").replace(")", "")) for r in rows[:lines])
        stream = f"BT /F1 10 Tf 50 790 Td 13 TL {shown} ET".encode("latin-1", "replace")
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
            b"/Contents %d 0 R >>" % len(objects)
        )
        kids.append(len(objects))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, obj)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def transcriber_token(path: Path) -> None:
    """A transcriber node for the test instance (test 5), added by a synthetic operator; its token to a private file."""
    from sqlalchemy import select

    from recallspring_api.db import new_session
    from recallspring_api.models import User
    from recallspring_api.security import hash_password
    from recallspring_api.services import transcription

    with new_session() as db:
        operator = db.scalar(select(User).where(User.role == "operator"))
        if operator is None:
            operator = User(
                username="lt-operator",
                password_hash=hash_password(secrets.token_urlsafe(18)),
                timezone="Europe/Ljubljana",
                role="operator",
            )
            db.add(operator)
            db.flush()
        _, token = transcription.add_node(db, operator, "Load test GPU", None)
        db.commit()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    print(f"transcriber token -> {path} (put it in loadtest.env as RS_TRANSCRIBER_TOKEN)")


def sections_of(web: Api, source_id: str, wait: float = 180) -> list[dict[str, Any]]:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        page = web.call("GET", f"/sources/{source_id}/sections")
        if page.get("sections"):
            return page["sections"]
        time.sleep(2)
    raise RuntimeError(f"source {source_id} was not parsed within {wait:.0f} s (is the worker running?)")


def history(conn: Api, username: str, n: int, question_ids: list[str], section_ids: list[str]) -> None:
    """One graded answer per concept, 1-9 days old, so some reviews are due today (as for a learner who has studied a
    while) and Review now, the due list and the outline have real work to do. Answered and graded through the
    connector like any answer, then only the answers' times are moved back, in this test database, and the review
    schedule replayed from that evidence."""
    from datetime import timedelta

    from sqlalchemy import select, update

    from recallspring_api import clock
    from recallspring_api.db import new_session
    from recallspring_api.models import Attempt, QuestionConcept, User
    from recallspring_api.services.reviews import recompute

    rng = random.Random(n)
    moved: dict[str, int] = {}
    for qid in question_ids[::2]:  # the first question of each concept
        made = conn.call(
            "POST",
            "/attempts",
            {
                "question_id": qid,
                "client_request_id": str(uuid.uuid4()),
                "kind": "answer",
                "answer_text": "A synthetic earlier answer.",
                "answer_mode": "closed_notes",
                "captured_via": "assistant_transcription",
            },
        )
        attempt = made.get("attempt_id") or made.get("id") or made["attempt"]["id"]
        conn.call(
            "POST",
            f"/attempts/{attempt}/assessments",
            {
                "status": "final",
                "grade": rng.choice([1, 2, 2, 3, 3, 4]),
                "confidence": "medium",
                "feedback": "Load test: a synthetic earlier grade.",
                "evidence_refs": section_ids[:1],
                "rubric_version": "loadtest-1",
            },
        )
        moved[attempt] = rng.randint(1, 9)
    with new_session() as db:
        for attempt, days in moved.items():
            db.execute(
                update(Attempt)
                .where(Attempt.id == uuid.UUID(attempt))
                .values(submitted_at=Attempt.submitted_at - timedelta(days=days))
            )
        user = db.scalar(select(User).where(User.username == username))
        concepts = db.scalars(
            select(QuestionConcept.concept_id).where(
                QuestionConcept.question_id.in_([uuid.UUID(q) for q in question_ids])
            )
        ).all()
        now = clock.now()
        recompute(db, user, sorted(set(concepts), key=str), now)
        db.commit()
    print(f"  {username}: {len(moved)} earlier graded answers, 1-9 days old")


def seed_learner(base: str, n: int, prefix: str, fake: str | None) -> dict[str, Any]:
    username = f"{prefix}{n:03d}"
    password, token = make_account(username)
    web = Api(base)
    login = web.http.post(f"{base}/api/v1/auth/login", json={"username": username, "password": password})
    if login.status_code != 200:
        raise RuntimeError(f"sign-in of {username} failed ({login.status_code})")
    conn = Api(base, token)

    # A new course on every run (a second seeding adds one, never mixes with the first); best on a fresh instance.
    course = conn.call("POST", "/courses", {"title": f"Load test course {n} ({RUN})", "kind": "course"})
    text, headings = text_for(n)
    source = conn.call(
        "POST",
        "/sources/text",
        {
            "course_id": course["id"],
            "title": f"Material {n}",
            "text": text,
            "format": "markdown",
        },
    )
    source_id = source.get("id") or source.get("source", {}).get("id")
    sections = sections_of(web, source_id)
    by_heading = {s["heading"].split("›")[-1].strip(): s["id"] for s in sections if s.get("heading")}
    drafts = [
        {
            "term": h.split(": ", 1)[1],
            "definition_draft": f"Synthetic concept {i + 1} of course {n}.",
            "source_section_ids": [by_heading[h]] if h in by_heading else [],
        }
        for i, h in enumerate(headings)
    ]
    concept_ids = ids_of(
        conn.call("POST", f"/courses/{course['id']}/concepts", {"concepts": drafts}),
        "term",
    )
    conn.call(
        "POST",
        "/learning",
        {
            "course_id": course["id"],
            "concept_ids": concept_ids,
            "title": "Synthetic summary",
            "text": "A synthetic summary for the load test.",
            "client_request_id": str(uuid.uuid4()),
        },
    )
    section_ids = list(by_heading.values())
    question_ids: list[str] = []
    for i, cid in enumerate(concept_ids):
        refs = [section_ids[i % len(section_ids)]] if section_ids else []
        drafts_q = [
            {
                "concept_ids": [cid],
                "bloom_level": level,
                "prompt": f"Explain synthetic concept {i + 1} (variant {v}) in your own words.",
                "expected_points": ["names the concept", "one example"],
                "source_refs": refs,
            }
            for v, level in ((1, 1), (2, 2))
        ]
        made = conn.call(
            "POST",
            "/questions",
            {
                "course_id": course["id"],
                "questions": drafts_q,
                "model_name": "loadtest",
            },
        )
        question_ids += ids_of(made, "prompt")

    history(conn, username, n, question_ids, section_ids)

    grading = False
    if fake:
        try:
            web.call(
                "PUT",
                "/settings/grading",
                {
                    "provider": "openai_compatible",
                    "base_url": fake,
                    "model": "loadtest-fake",
                    "api_key": "loadtest-not-a-key",
                    "monthly_limit_usd": 1000,
                    "mode": "when_asked",
                    "price_in_per_mtok": 0.01,
                    "price_out_per_mtok": 0.01,
                },
            )
            grading = True
        except RuntimeError as exc:
            print(f"  {username}: grading not set up ({exc})", file=sys.stderr)
    return {
        "username": username,
        "password": password,
        "token": token,
        "course_id": course["id"],
        "concept_ids": concept_ids,
        "question_ids": question_ids,
        "section_ids": section_ids,
        "grading": grading,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--learners", type=int, default=20)
    p.add_argument("--prefix", default="lt")
    p.add_argument("--api", default="http://127.0.0.1:4318")
    p.add_argument(
        "--fake-provider",
        default="http://fakeprovider:8080/v1",
        help="empty: no in-app grading",
    )
    p.add_argument("--out", default="/data/loadtest/accounts.json")
    p.add_argument("--parallel", type=int, default=8, help="learners seeded at the same time")
    p.add_argument(
        "--transcriber-token-out",
        default="",
        help="also add a transcriber node (test 5)",
    )
    args = p.parse_args(argv)
    guard()
    if args.transcriber_token_out:
        transcriber_token(Path(args.transcriber_token_out))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    def one(n: int) -> dict[str, Any]:
        acc = seed_learner(args.api, n, args.prefix, args.fake_provider or None)
        print(f"{acc['username']}: {len(acc['question_ids'])} questions", flush=True)
        return acc

    # Several at once: setting up grading waits 5-30 s for the (fake) model, like a real grading test.
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        accounts = list(pool.map(one, range(1, args.learners + 1)))
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(accounts, fh)
    out.with_name("sample.pdf").write_bytes(sample_pdf())  # what the uploader sends
    print(f"{len(accounts)} learners in {time.monotonic() - started:.0f} s -> {out} (and sample.pdf)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
