"""A stand-in for an OpenAI-compatible model provider, for load tests only (tools/loadtest/README.md).

``POST /v1/chat/completions`` answers after a random wait (``FAKE_MIN_SECONDS``..``FAKE_MAX_SECONDS``, default 5-30,
about what a learner waits for a real model), so RecallSpring's grading holds its connection as long as with a real
provider, without a key and without cost. An assessment request gets a valid provisional grade that says it is
synthetic; any other structured request gets the smallest JSON that fits its schema. ``GET /v1/models`` lists one
model. Any bearer key is accepted.

Standard library only: it runs in the RecallSpring image (``python fake_provider.py``). Never point a server with real
learners at it: the grades it returns mean nothing.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL = "loadtest-fake"
MAX_BODY = 4 * 1024 * 1024

ASSESSMENT = {
    "status": "provisional",
    "grade": 2,
    "feedback": "Load test: a synthetic grade from the fake provider, not a real assessment.",
    "confidence": "low",
    "rubric_version": "loadtest-1",
    "evidence_refs": [],
    "strengths": [],
    "gaps": [],
    "remediation": None,
    "rubric_scores": {},
}


def instance(schema: Any, root: dict[str, Any] | None = None) -> Any:
    """The smallest value that fits a JSON schema (strict-mode subset: $ref, anyOf/oneOf, enum, const, types)."""
    root = root if root is not None else schema
    if not isinstance(schema, dict):
        return None
    if "$ref" in schema:
        ref = schema["$ref"]
        node: Any = root
        for part in ref.removeprefix("#/").split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        return instance(node, root)
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if schema.get(key):
            options = [o for o in schema[key] if not (isinstance(o, dict) and o.get("type") == "null")]
            return instance((options or schema[key])[0], root)
    kind = schema.get("type")
    if isinstance(kind, list):
        kinds = [k for k in kind if k != "null"]
        kind = kinds[0] if kinds else "null"
    if kind == "object" or "properties" in schema:
        return {name: instance(sub, root) for name, sub in schema.get("properties", {}).items()}
    if kind == "array":
        return [instance(schema.get("items", {}), root) for _ in range(int(schema.get("minItems", 0)))]
    if kind == "string":
        fmt = schema.get("format")
        if fmt == "uuid":
            return str(uuid.uuid4())
        if fmt == "date-time":
            return datetime.now(UTC).isoformat()
        if fmt == "date":
            return datetime.now(UTC).date().isoformat()
        return "x" * max(int(schema.get("minLength", 1)), 1)
    if kind in ("integer", "number"):
        low = schema.get("minimum", schema.get("exclusiveMinimum", -1) + 1)
        return int(low) if kind == "integer" else float(low)
    if kind == "boolean":
        return False
    return None


def answer(body: dict[str, Any]) -> str:
    """The reply text for one chat completion request."""
    fmt = body.get("response_format") or {}
    spec = fmt.get("json_schema") or {}
    if spec.get("name") == "assessment":
        return json.dumps(ASSESSMENT)
    if spec.get("schema"):
        return json.dumps(instance(spec["schema"]))
    return "OK"


def wait_seconds() -> float:
    low = float(os.environ.get("FAKE_MIN_SECONDS", "5"))
    high = float(os.environ.get("FAKE_MAX_SECONDS", "30"))
    return random.uniform(low, max(low, high))


class Handler(BaseHTTPRequestHandler):
    server_version = "loadtest-fake/1"
    counter = 0
    lock = threading.Lock()

    def log_message(self, format: str, *args: Any) -> None:
        pass  # one line per request would be most of the output; the summary goes to stdout instead

    def _json(self, status: int, payload: Any) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            self._json(
                200,
                {
                    "object": "list",
                    "data": [{"id": MODEL, "object": "model", "owned_by": "loadtest"}],
                },
            )
        elif self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": {"code": "not_found", "message": "unknown path"}})

    def do_POST(self) -> None:
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json(404, {"error": {"code": "not_found", "message": "unknown path"}})
            return
        size = int(self.headers.get("Content-Length") or 0)
        if size <= 0 or size > MAX_BODY:
            self._json(400, {"error": {"code": "bad_request", "message": "body size"}})
            return
        try:
            body = json.loads(self.rfile.read(size))
        except ValueError:
            self._json(400, {"error": {"code": "bad_request", "message": "not JSON"}})
            return
        time.sleep(wait_seconds())
        content = answer(body if isinstance(body, dict) else {})
        with Handler.lock:
            Handler.counter += 1
        self._json(
            200,
            {
                "id": f"chatcmpl-{uuid.uuid4().hex}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model") or MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": size // 4,
                    "completion_tokens": len(content) // 4,
                    "total_tokens": size // 4 + len(content) // 4,
                },
            },
        )


def main() -> None:
    port = int(os.environ.get("FAKE_PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    print(
        f"fake provider on :{port}, waits {os.environ.get('FAKE_MIN_SECONDS', '5')}-"
        f"{os.environ.get('FAKE_MAX_SECONDS', '30')} s",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
