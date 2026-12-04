"""The node's round: lease, download, transcribe, send; failures are reported and never stop the node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from recallspring_transcriber.node import Config, Node

PIECES = [
    {"id": "11111111-aaaa", "seconds": 180.0, "language": "sl", "audio": "/transcriber/pieces/11111111-aaaa/audio"},
    {"id": "22222222-bbbb", "seconds": 120.0, "language": None, "audio": "/transcriber/pieces/22222222-bbbb/audio"},
]


class FakeEngine:
    name, device = "small", "cpu"

    def __init__(self) -> None:
        self.seen: list[tuple[bytes, str | None]] = []

    def transcribe(self, path: Path, language: str | None) -> tuple[list[dict[str, Any]], str | None]:
        data = path.read_bytes()
        self.seen.append((data, language))
        if data == b"broken":
            raise ValueError("cannot decode")
        return [{"start": 0.0, "end": 2.0, "text": "Dober dan."}], language or "en"


def server(audio: dict[str, bytes]) -> tuple[httpx.Client, list[tuple[str, Any]]]:
    calls: list[tuple[str, Any]] = []
    served = {"lease": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer rsn_test"
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        calls.append((path, body))
        if path.endswith("/transcriber/lease"):
            served["lease"] += 1
            return httpx.Response(200, json={"pieces": PIECES if served["lease"] == 1 else []})
        if path.endswith("/audio"):
            return httpx.Response(200, content=audio[path.split("/")[-2]])
        return httpx.Response(200, json={"accepted": True})

    client = httpx.Client(
        base_url="https://rs.example",
        transport=httpx.MockTransport(handle),
        headers={"Authorization": "Bearer rsn_test"},
    )
    return client, calls


def test_a_round_sends_text_and_reports_a_bad_piece() -> None:
    client, calls = server({"11111111-aaaa": b"fLaC-one", "22222222-bbbb": b"broken"})
    engine = FakeEngine()
    node = Node(Config(url="https://rs.example", token="rsn_test"), engine, client)
    assert node.work_once() == 2
    assert engine.seen == [(b"fLaC-one", "sl"), (b"broken", None)]
    lease = calls[0]
    assert lease == ("/api/v1/transcriber/lease", {"batch": 2, "model": "small", "device": "cpu", "speed": None})
    result = next(body for path, body in calls if path.endswith("11111111-aaaa/result"))
    assert result == {
        "segments": [{"start": 0.0, "end": 2.0, "text": "Dober dan."}],
        "language": "sl",
        "model": "small",
    }
    assert ("/api/v1/transcriber/pieces/22222222-bbbb/fail", {"reason": "ValueError"}) in calls
    assert node.speed is not None and node._busy == set()
    assert node.work_once() == 0  # nothing more to do


def test_settings_must_point_at_recallspring_with_a_node_token() -> None:
    with pytest.raises(SystemExit):
        Config.from_env({"RS_URL": "http://rs.example", "RS_NODE_TOKEN": "rsn_x"})  # plain http to a remote host
    inside = Config.from_env({"RS_URL": "http://api:4318", "RS_NODE_TOKEN": "rsn_x", "RS_ALLOW_HTTP": "1"})
    assert inside.url == "http://api:4318"
    with pytest.raises(SystemExit):
        Config.from_env({"RS_URL": "https://rs.example", "RS_NODE_TOKEN": "abc"})
    c = Config.from_env(
        {"RS_URL": "https://rs.example/", "RS_NODE_TOKEN": "rsn_x", "RS_PIECES": "50", "RS_MODEL": "large-v3"}
    )
    assert (c.url, c.pieces, c.model, c.batch) == ("https://rs.example", 16, "large-v3", 8)
