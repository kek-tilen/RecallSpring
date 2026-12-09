"""Load-test learners for a RecallSpring TEST instance (tools/loadtest/README.md). Never aim it at a server with real
learners: run.sh refuses any address but 127.0.0.1 and the accounts exist only in the test instance.

Three kinds of learner, with the think times of an active learner (an assistant tool call every 15-45 s):

* ``AssistantLearner``: the connector's tool calls over MCP (study context, due reviews, outline, notes, search,
  answer and record a grade), one call every 15-45 s.
* ``WebLearner``: the web app's pages (Today, reviews, results, library) and, every few minutes, an answer graded in
  the app, which waits 5-30 s for the fake provider.
* ``Uploader``: a PDF or text upload every 1-3 minutes, then waits until it is parsed.

The load profile comes from ``LOADTEST_PROFILE`` (smoke, load, stress, spike, uploads, soak) and ``LOADTEST_L`` (the
learner count the profile is built on); see ``Profile``.
"""

from __future__ import annotations

import io
import json
import os
import random
import time
import uuid
from collections import deque
from itertools import count
from pathlib import Path
from typing import Any

from locust import HttpUser, LoadTestShape, between, events, task

ACCOUNTS = json.loads(Path(os.environ.get("LOADTEST_ACCOUNTS", "accounts.json")).read_text(encoding="utf-8"))
API = os.environ.get("LOADTEST_API", "http://127.0.0.1:4418")
MCP = os.environ.get("LOADTEST_MCP", "http://127.0.0.1:4419")
PDF = Path(os.environ.get("LOADTEST_ACCOUNTS", "accounts.json")).with_name("sample.pdf")  # written by seed.py
_next = count()
THINK = float(os.environ.get("LOADTEST_THINK_SCALE", "1"))  # below 1 only to check the scenarios quickly


def think(low: float, high: float) -> Any:
    return between(low * THINK, high * THINK)


def account() -> dict[str, Any]:
    """Each virtual learner takes the next synthetic account (round robin when there are more users than accounts)."""
    return ACCOUNTS[next(_next) % len(ACCOUNTS)]


class AssistantLearner(HttpUser):
    host = MCP
    weight = 6
    wait_time = think(15, 45)

    def on_start(self) -> None:
        self.acc = account()
        self.ids = count(1)
        self.session_id = ""
        self.headers = {
            "Authorization": f"Bearer {self.acc['token']}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        r = self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "recallspring-loadtest", "version": "1"},
            },
            "mcp initialize",
        )
        if r is not None:
            self.session_id = r.headers.get("mcp-session-id", "")
            self.headers["Mcp-Session-Id"] = self.session_id
            self.headers["MCP-Protocol-Version"] = r.json().get("result", {}).get("protocolVersion", "2025-06-18")
            self.client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=self.headers,
                name="mcp initialized",
            )

    def _rpc(self, method: str, params: dict[str, Any], name: str) -> Any:
        body = {
            "jsonrpc": "2.0",
            "id": next(self.ids),
            "method": method,
            "params": params,
        }
        with self.client.post("/mcp", json=body, headers=self.headers, name=name, catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")
                return None
            try:
                data = r.json()
            except ValueError:
                r.failure("not JSON")
                return None
            if "error" in data or data.get("result", {}).get("isError"):
                r.failure(json.dumps(data)[:200])
                return None
            r.success()
            return r

    def tool(self, name: str, **arguments: Any) -> Any:
        r = self._rpc("tools/call", {"name": name, "arguments": arguments}, f"tool {name}")
        if r is None:
            return None
        text = "".join(c.get("text", "") for c in r.json()["result"].get("content", []) if c.get("type") == "text")
        try:
            return json.loads(text)
        except ValueError:
            return text

    @task(4)
    def study_context(self) -> None:
        self.tool("get_study_context", course_id=self.acc["course_id"])

    @task(4)
    def due_reviews(self) -> None:
        self.tool("get_due_reviews", course_id=self.acc["course_id"])

    @task(3)
    def outline(self) -> None:
        self.tool("get_course_outline", course_id=self.acc["course_id"])

    @task(2)
    def notes(self) -> None:
        self.tool("get_notes", course_id=self.acc["course_id"])

    @task(2)
    def search(self) -> None:
        self.tool(
            "search_sources",
            query=random.choice(["protein", "network", "matrix", "theorem"]),
            course_id=self.acc["course_id"],
        )

    @task(4)
    def answer_and_grade(self) -> None:
        if not self.acc["question_ids"]:
            return
        made = self.tool(
            "submit_chat_answer",
            question_id=random.choice(self.acc["question_ids"]),
            answer_text="A synthetic answer written by the load test.",
        )
        attempt = made.get("attempt_id") or made.get("id") if isinstance(made, dict) else None
        if attempt:
            self.tool(
                "record_assessment",
                attempt_id=attempt,
                status="provisional",
                confidence="low",
                grade=2,
                feedback="Load test: synthetic grade.",
            )

    @task(1)
    def note(self) -> None:
        self.tool(
            "save_chat_note",
            course_id=self.acc["course_id"],
            title="Load test note",
            text="A synthetic note.",
            client_request_id=str(uuid.uuid4()),
        )


class WebUser(HttpUser):
    """Signs in like the web app: a session cookie, CSRF and Idempotency-Key headers on writes."""

    abstract = True
    host = API

    def on_start(self) -> None:
        self.acc = account()
        with self.client.post(
            "/api/v1/auth/login",
            json={"username": self.acc["username"], "password": self.acc["password"]},
            name="sign in",
            catch_response=True,
        ) as r:
            if r.status_code != 200:
                r.failure(f"HTTP {r.status_code}")

    def write_headers(self) -> dict[str, str]:
        return {
            "X-CSRF-Token": self.client.cookies.get("rs_csrf") or "",
            "Idempotency-Key": str(uuid.uuid4()),
        }

    def get(self, path: str, name: str | None = None, **params: Any) -> Any:
        r = self.client.get(f"/api/v1{path}", params=params or None, name=name or path)
        return r.json() if r.status_code == 200 else None

    def post(self, path: str, body: Any = None, name: str | None = None) -> Any:
        r = self.client.post(f"/api/v1{path}", json=body, headers=self.write_headers(), name=name or path)
        return r.json() if r.status_code in (200, 201, 202) and r.content else None


class WebLearner(WebUser):
    weight = 3
    wait_time = think(20, 60)

    @task(5)
    def today(self) -> None:
        for path in (
            "/dashboard",
            "/overview/week",
            "/reviews/due",
            "/overview/courses",
        ):
            self.get(path)

    @task(3)
    def review_run(self) -> None:
        started = self.post("/reviews/runs", {"course_id": self.acc["course_id"]}, name="/reviews/runs")
        run = started.get("run") if isinstance(started, dict) else None  # null when nothing is due here
        if isinstance(run, dict) and run.get("id"):
            self.get(f"/reviews/runs/{run['id']}", name="/reviews/runs/{id}")
            self.post(f"/reviews/runs/{run['id']}/end", {}, name="/reviews/runs/{id}/end")

    @task(2)
    def results(self) -> None:
        self.get("/results/answers")
        self.get(f"/courses/{self.acc['course_id']}/overview", name="/courses/{id}/overview")

    @task(2)
    def library(self) -> None:
        self.get("/sources", name="/sources", course_id=self.acc["course_id"])
        self.get(
            "/sources/search",
            name="/sources/search",
            q=random.choice(["signal", "matrix", "packet"]),
        )

    @task(1)
    def answer_graded_in_app(self) -> None:
        """Waits for the fake provider (5-30 s): the server must stay responsive for everyone else meanwhile."""
        if not (self.acc["question_ids"] and self.acc.get("grading")):
            return
        made = self.post(
            "/attempts",
            {
                "question_id": random.choice(self.acc["question_ids"]),
                "client_request_id": str(uuid.uuid4()),
                "kind": "answer",
                "answer_text": "A synthetic answer from the web app.",
                "answer_mode": "closed_notes",
            },
            name="/attempts",
        )
        if isinstance(made, dict) and (made.get("attempt_id") or made.get("id")):
            attempt = made.get("attempt_id") or made.get("id")
            self.client.post(
                f"/api/v1/attempts/{attempt}/evaluate",
                headers=self.write_headers(),
                name="/attempts/{id}/evaluate (waits for the model)",
                timeout=120,
            )


class Uploader(WebUser):
    weight = 1
    wait_time = think(60, 180)

    @task
    def upload(self) -> None:
        unique = uuid.uuid4().hex.encode()  # a new file every time, never a duplicate of an earlier upload
        if PDF.exists():
            name, data, kind = (
                f"loadtest-{unique[:8].decode()}.pdf",
                PDF.read_bytes() + b"%" + unique + b"\n",
                "application/pdf",
            )
        else:
            name, data, kind = (
                f"loadtest-{unique[:8].decode()}.md",
                b"# Upload " + unique + b"\n\n" + b"text " * 4000,
                "text/markdown",
            )
        r = self.client.post(
            "/api/v1/sources",
            files={"file": (name, io.BytesIO(data), kind)},
            data={"course_id": self.acc["course_id"]},
            headers=self.write_headers(),
            name="/sources upload",
        )
        if r.status_code not in (200, 201):
            return
        source = r.json().get("id")
        started = time.monotonic()
        while source and time.monotonic() - started < 600:
            page = self.get(f"/sources/{source}/sections", name="/sources/{id}/sections (waiting)")
            if isinstance(page, dict) and page.get("sections"):
                events.request.fire(
                    request_type="JOB",
                    name="upload parsed (s to ready)",
                    response_time=(time.monotonic() - started) * 1000,
                    response_length=0,
                    exception=None,
                    context={},
                )
                return
            time.sleep(4)  # not 5: the server closes an idle connection after 5 s, and reusing it then fails


WINDOW: deque[tuple[float, float, bool]] = deque()  # (when, response time ms, failed) of ordinary requests


@events.request.add_listener
def _remember(request_type: str, name: str, response_time: float, exception: Any, **_: Any) -> None:
    """The stress criterion leaves out what waits on purpose: grading by the model (5-30 s) and parsing an upload."""
    if request_type == "JOB" or "waits for the model" in name:
        return
    WINDOW.append((time.monotonic(), response_time, exception is not None))


class Profile(LoadTestShape):
    """(users, spawn rate) over time for each test of the capacity test plan."""

    def __init__(self) -> None:
        super().__init__()
        self.kind = os.environ.get("LOADTEST_PROFILE", "smoke")
        self.L = int(os.environ.get("LOADTEST_L", "30"))
        self.max_users = int(os.environ.get("LOADTEST_MAX", "400"))
        self.p95_limit = float(os.environ.get("LOADTEST_P95_MS", "1000"))
        self.fail_limit = float(os.environ.get("LOADTEST_FAIL_RATIO", "0.005"))
        self.broke_at: int | None = None
        self.recovering_since: float | None = None

    def _breached(self) -> bool:
        """The criterion over the last minute of ordinary requests (WINDOW): p95 or the share of failures."""
        cutoff = time.monotonic() - 60
        while WINDOW and WINDOW[0][0] < cutoff:
            WINDOW.popleft()
        if len(WINDOW) < 50:
            return False
        times = sorted(rt for _, rt, _ in WINDOW)
        p95 = times[int(0.95 * (len(times) - 1))]
        failures = sum(1 for *_, f in WINDOW if f)
        # At least 3 failures: with ~100 requests a minute, one stray failure alone would already be 1 %.
        return p95 > self.p95_limit or (failures >= 3 and failures / len(WINDOW) > self.fail_limit)

    def tick(self) -> tuple[int, float] | None:
        t = self.get_run_time()
        L = self.L
        if self.kind == "smoke":
            return (3, 1) if t < float(os.environ.get("LOADTEST_SECONDS", "600")) else None
        if self.kind == "load":
            return (L, max(L / 300, 0.1)) if t < 2100 else None
        if self.kind == "uploads":
            return (max(L // 2, 1), 1) if t < 900 else None
        if self.kind == "soak":
            return (max(int(0.7 * L), 1), max(L / 300, 0.1)) if t < 4 * 3600 else None
        if self.kind == "spike":
            S = int(1.5 * L)
            for start, users, rate in (
                (0, 5, 1),
                (120, S, S / 30),
                (420, 5, S / 30),
                (540, S, S / 30),
                (840, 5, S / 30),
            ):
                if t < start:
                    break
                current = (users, rate)
            return current if t < 900 else None
        if self.kind == "stress":
            if self.recovering_since is not None:
                return (5, 10) if t - self.recovering_since < 300 else None
            step = int(t // 180)
            start = int(os.environ.get("LOADTEST_START", "10"))  # a second run goes on where the first stopped
            users = min(start + 10 * step, self.max_users)
            at_step_end = t % 180 > 170
            breached = at_step_end and step > 0 and self._breached()
            if breached or t >= 3600 or users >= self.max_users:
                self.broke_at = users
                self.recovering_since = t
                text = (
                    f"criterion first missed at about {users} learners after {t:.0f} s\n"
                    if breached
                    else f"no criterion missed up to {users} learners (limit of the run after {t:.0f} s)\n"
                )
                Path(os.environ.get("LOADTEST_OUT", ".")).joinpath("stress-limit.txt").write_text(
                    text, encoding="utf-8"
                )
                return (5, 10)
            return (users, 2)
        raise SystemExit(f"unknown LOADTEST_PROFILE {self.kind!r}")
