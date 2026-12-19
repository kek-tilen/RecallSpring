"""The operator's message to everybody on the server (2026-12-19): on Today until each one closes it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from recallspring_api.db import new_session
from recallspring_api.main import create_app
from recallspring_api.models import AuditEvent, ServerMessage, ServerMessageClose
from recallspring_api.services import recovery

from .conftest import PASSWORD, Api, FrozenClock, make_user

WORDS = {"title": "RecallSpring was not available today", "text": "From 14:20 to 15:07.\nWe are sorry.", "days": 7}


@pytest.fixture
def learner(owner_api: Api) -> Api:
    make_user("ana")
    api = Api(TestClient(create_app()))
    assert api.login("ana", PASSWORD).status_code == 200
    return api


def _today(api: Api) -> Any:
    return api.get("/dashboard").json()["message"]


def _count(table: Any) -> int:
    with new_session() as db:
        return int(db.scalar(select(func.count()).select_from(table)) or 0)


def test_everybody_sees_it_until_they_close_it(owner_api: Api, learner: Api) -> None:
    assert owner_api.get("/server/message").json() == {"message": None, "learners": 1}
    assert _today(learner) is None
    shown = owner_api.post("/server/message", {**WORDS, "title": "  RecallSpring was\nnot available today "})
    assert shown.status_code == 200, shown.text
    message = _today(learner)
    assert (message["title"], message["text"]) == (WORDS["title"], WORDS["text"])
    assert _today(owner_api)["id"] == message["id"]  # the operator sees what the learners see

    for _ in range(2):  # closing twice (two devices) is fine
        assert learner.post("/server-message/close", {"id": message["id"]}).status_code == 204
    assert _today(learner) is None and _today(owner_api) is not None
    assert owner_api.post("/server-message/close", {"id": message["id"]}).status_code == 204
    assert owner_api.get("/server/message").json()["message"]["closed_by"] == 1  # learners only


def test_a_new_one_takes_its_place_also_for_who_closed_the_last(owner_api: Api, learner: Api) -> None:
    owner_api.post("/server/message", WORDS)
    first = _today(learner)["id"]
    learner.post("/server-message/close", {"id": first})
    owner_api.post("/server/message", {**WORDS, "title": "Planned work tonight"})
    assert _today(learner)["title"] == "Planned work tonight"
    assert learner.post("/server-message/close", {"id": first}).status_code == 204  # an old page: nothing to close
    assert _today(learner) is not None
    assert (_count(ServerMessage), _count(ServerMessageClose)) == (1, 0)


def test_it_ends_by_itself_and_can_be_taken_back(owner_api: Api, learner: Api, frozen: FrozenClock) -> None:
    owner_api.post("/server/message", {**WORDS, "days": 1})
    frozen.advance(hours=23)
    assert _today(learner) is not None
    frozen.advance(hours=1)
    assert _today(learner) is None
    assert owner_api.get("/server/message").json()["message"]["ended"] is True

    owner_api.post("/server/message", WORDS)
    assert owner_api.post("/server/message/take-back").json()["message"] is None
    assert owner_api.post("/server/message/take-back").status_code == 200  # again: nothing left, no audit
    assert _today(learner) is None
    with new_session() as db:
        rows = db.execute(select(AuditEvent.action, AuditEvent.details).order_by(AuditEvent.id)).all()
    ours = [(a, d) for a, d in rows if a.startswith("server_message.")]
    assert [a for a, _ in ours].count("server_message.taken_back") == 1
    assert WORDS["text"] not in str(ours) and WORDS["title"] not in str(ours)


def test_only_the_operator_writes_it(learner: Api) -> None:
    for refused in (
        learner.get("/server/message"),
        learner.post("/server/message", WORDS),
        learner.post("/server/message/take-back"),
    ):
        assert refused.status_code == 403 and refused.json()["code"] == "operator_only"


def test_what_it_refuses(owner_api: Api) -> None:
    for bad in ({"title": " "}, {"text": "\n"}, {"title": "x" * 121}, {"text": "x" * 1001}, {"days": 0}, {"days": 31}):
        assert owner_api.post("/server/message", {**WORDS, **bad}).status_code == 422, bad
    assert owner_api.post("/server-message/close", {"id": str(uuid.uuid4())}).status_code == 204
    assert _count(ServerMessage) == 0


def test_a_restored_server_does_not_show_an_old_message() -> None:
    assert "server_messages" in recovery.RESET_TABLES
