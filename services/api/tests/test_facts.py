"""Facts (ADR-015, 2026-11-29): checked without a model, scheduled by FSRS-6, more often before an exam."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from recallspring_api.ingest.jobs import run_pending
from recallspring_api.learning import facts as policy

from .conftest import Api, ConnectorApi, FrozenClock
from .test_planning_and_simulations import course_with_concepts, target

D = date.fromisoformat
PORTS_MD = "# Ports\n\nHTTPS uses TCP port 443 by default.\n\n# Names\n\nDNS stands for Domain Name System.\n"

# ---------------------------------------------------------------- checking and scheduling (pure)


def test_answers_are_checked_without_a_model() -> None:
    https = ["443"]
    assert policy.check(" 443 ", https) == "right"
    assert policy.check("433", https) == "wrong"  # numbers must be exact, never "close"
    assert policy.check("ssh.", ["SSH", "Secure Shell"]) == "right"
    assert policy.check("secure shell", ["SSH", "Secure Shell"]) == "right"  # any accepted answer
    assert policy.check("Secure Shel", ["SSH", "Secure Shell"]) == "close"  # one letter off: the learner decides
    assert policy.check("SHH", ["SSH"]) == "wrong"  # too short for one letter off to be close
    assert policy.check("sifriranje", ["šifriranje"]) == "close"  # only diacritics differ
    assert policy.check("TCP 443", ["443/TCP"]) == "right"  # several parts in any order
    assert policy.check("", https) == "wrong"


def test_the_schedule_is_a_deterministic_fsrs6_replay_of_one_answer_a_day() -> None:
    answers = [
        (policy._midnight(D("2026-11-20")), D("2026-11-20"), True),  # noqa: SLF001
        (policy._midnight(D("2026-11-20")) + timedelta(hours=2), D("2026-11-20"), False),  # noqa: SLF001 - later
        (policy._midnight(D("2026-11-22")), D("2026-11-22"), True),  # noqa: SLF001
    ]
    reviews = policy.first_per_day(answers)
    assert reviews == [policy.FactReview(D("2026-11-20"), True), policy.FactReview(D("2026-11-22"), True)]
    one, again = policy.replay(reviews), policy.replay(reviews)
    assert one == again and one.state == "recalled" and one.due == D("2026-12-03") and one.lapses == 0
    missed = policy.replay([*reviews, policy.FactReview(D("2026-12-03"), False)])
    # FSRS-6 after a miss: stability about 1.5 days, so back in 2 days (every day only shortly before an exam)
    assert missed.state == "learning" and missed.due == D("2026-12-05") and missed.lapses == 1
    assert policy.replay([]).state == "new" and policy.replay([]).due is None
    # Right only on the day it was learnt: still learning (2026-11-30); the dates are the same either way.
    first_day = policy.replay(reviews[:1])
    assert first_day.state == "learning" and first_day.due == D("2026-11-22")
    assert policy.replay(
        [policy.FactReview(D("2026-11-20"), False), policy.FactReview(D("2026-11-21"), True)]
    ).state == ("recalled")


def test_an_exam_brings_facts_back_before_it() -> None:
    reviews = [policy.FactReview(D("2026-11-20"), True), policy.FactReview(D("2026-11-22"), True)]
    schedule = policy.replay(reviews)  # due 3 Dec
    # expected recall on the exam morning (1 Dec) is about 0.91, under 0.95: back the day before the exam
    assert policy.due_with_exam(schedule, reviews, policy.Exam(D("2026-12-01"), 0.95), D("2026-11-23")) == (
        D("2026-11-30"),
        "exam_cap",
    )
    assert policy.due_with_exam(schedule, reviews, policy.Exam(D("2026-12-05"), 0.95), D("2026-11-23")) == (
        D("2026-12-03"),
        "fsrs",
    )
    # a miss in the last week: back every day until recalled on 3 separate days since
    missed = [policy.FactReview(D("2026-11-20"), True), policy.FactReview(D("2026-11-28"), False)]
    after = [*missed, policy.FactReview(D("2026-11-29"), True)]
    exam = policy.Exam(D("2026-12-03"), 0.90)
    assert policy.due_with_exam(policy.replay(after), after, exam, D("2026-11-29")) == (D("2026-11-30"), "relearn")
    assert policy.due_with_exam(policy.replay(after), after, None, D("2026-11-29")) == (D("2026-12-02"), "fsrs")


def test_pace_suggests_more_new_facts_only_when_needed() -> None:
    exam = policy.Exam(D("2026-12-10"), 0.90)
    assert policy.pace(200, 15, exam, D("2026-11-29")).suggested == 25  # 8 days left to introduce them
    enough = policy.pace(44, 15, policy.Exam(D("2026-12-12"), 0.90), D("2026-11-29"))
    assert enough.enough and enough.suggested is None
    late = policy.pace(10, 15, policy.Exam(D("2026-12-01"), 0.90), D("2026-11-29"))
    assert not late.enough and late.suggested is None  # too late for 3 days: no number to offer


# ---------------------------------------------------------------- the API


def _course_with_sections(api: Api, conn: ConnectorApi) -> tuple[str, str, list[str]]:
    course, ids = course_with_concepts(api, conn, ["Ports"], title="Networks")
    source = api.paste(course, PORTS_MD).json()
    run_pending()
    return course, ids["Ports"], [s["id"] for s in api.sections(source["id"])]


def _answer(api: Api, fact_id: str, text: str = "", mode: str = "typed", key: str | None = None) -> Any:
    body = {"client_request_id": key or str(uuid.uuid4()), "mode": mode, "text": text, "answer_seconds": 4}
    return api.post(f"/facts/{fact_id}/answers", body)


def _facts(api: Api, course: str) -> dict[str, Any]:
    return api.get(f"/courses/{course}/facts").json()


def test_the_assistant_adds_facts_and_the_learner_goes_through_them(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    course, concept, sections = _course_with_sections(owner_api, conn)
    https = {
        "prompt": "Default port of HTTPS?",
        "answer": "443",
        "group": "Ports",
        "concept_id": concept,
        "source_refs": [sections[0]],
        "reverse": {"prompt": "Which protocol uses port 443 by default?", "answer": "HTTPS"},
    }
    dns = {"prompt": "What does DNS stand for?", "answer": "Domain Name System", "source_refs": [sections[1]]}
    # Sources must be sections of this course.
    bad = conn.post("/facts", {"course_id": course, "facts": [{**dns, "source_refs": [str(uuid.uuid4())]}]})
    assert bad.status_code == 422 and bad.json()["code"] == "unknown_source_refs"
    r = conn.post("/facts", {"course_id": course, "facts": [https, dns, {**dns, "answer": "x"}], "model_name": "m1"})
    assert r.status_code == 201, r.text
    assert len(r.json()["created"]) == 3 and r.json()["skipped"] == ["What does DNS stand for?"]
    again = conn.post("/facts", {"course_id": course, "facts": [dns]})
    assert again.json() == {"created": [], "skipped": ["What does DNS stand for?"]}  # never twice

    listed = _facts(owner_api, course)
    assert listed["summary"] | {"pace": None} == {
        "course_id": course,
        "total": 3,
        "recalled": 0,
        "learning": 0,
        "new": 3,
        "due": 0,
        "new_today": 2,  # not both ways of a fact on one day
        "minutes": 1,
        "pace": None,
    }
    by_prompt = {f["prompt"]: f for f in listed["items"]}
    fwd, back, name = (by_prompt[p] for p in [https["prompt"], https["reverse"]["prompt"], dns["prompt"]])
    assert fwd["pair_id"] == back["id"] and back["pair_id"] == fwd["id"] and name["pair_id"] is None
    assert fwd["created_by"] == "assistant" and fwd["status"] == "new" and fwd["sources"] == ["§ Ports"]
    assert conn.get("/facts", course_id=course).json()["summary"]["total"] == 3

    # Today's round: new facts are shown with their answer; never both ways of a fact on one day.
    items = owner_api.get(f"/courses/{course}/facts/round").json()["items"]
    assert [(i["fact_id"], i["new"], i["answer"]) for i in items] == [
        (fwd["id"], True, "443"),
        (name["id"], True, "Domain Name System"),
    ]
    assert items[0]["numeric"] is True and items[1]["numeric"] is False

    key = str(uuid.uuid4())
    right = _answer(owner_api, fwd["id"], " 443", key=key).json()
    assert right | {"answer_id": None} == {
        "answer_id": None,
        "fact_id": fwd["id"],
        "mode": "typed",
        "result": "right",
        "written": " 443",  # saved exactly as typed
        "answer": "443",
        "accepted": [],
        "decided": True,
        "passed": True,
        "counted": True,
        "next_due_on": "2026-11-21",
    }
    assert _answer(owner_api, fwd["id"], "something else", key=key).json()["answer_id"] == right["answer_id"]
    later = _answer(owner_api, fwd["id"], "80").json()  # a second try the same day never moves the date
    assert later["result"] == "wrong" and later["counted"] is False and later["next_due_on"] is None

    close = _answer(owner_api, name["id"], "Domain name sistem").json()
    assert close["result"] == "close" and close["decided"] is False
    decided = owner_api.post(f"/facts/answers/{close['answer_id']}/decision", {"decision": "right"}).json()
    assert decided["passed"] is True and decided["counted"] is True and decided["next_due_on"] == "2026-11-21"
    assert owner_api.post(f"/facts/answers/{close['answer_id']}/decision", {"decision": "wrong"}).status_code == 409
    checked = owner_api.post(f"/facts/answers/{right['answer_id']}/decision", {"decision": "wrong"})
    assert checked.status_code == 409

    # The other way round waits for a day the first way was not asked.
    assert owner_api.get(f"/courses/{course}/facts/round").json()["items"] == []
    frozen.advance(days=2)
    due = owner_api.get(f"/courses/{course}/facts/round").json()["items"]
    assert [(i["fact_id"], i["new"], i["answer"]) for i in due] == [(fwd["id"], False, None), (name["id"], False, None)]
    assert owner_api.get("/facts/due").json()["items"] == [
        {"course_id": course, "due": 2, "new_today": 0, "minutes": 1}
    ]
    shown = _answer(owner_api, fwd["id"], mode="shown").json()
    assert shown["decided"] is False and shown["written"] == ""
    missed = owner_api.post(f"/facts/answers/{shown['answer_id']}/decision", {"decision": "wrong"}).json()
    assert missed["passed"] is False and missed["next_due_on"] == "2026-11-22"
    after = {f["id"]: f for f in _facts(owner_api, course)["items"]}
    assert after[fwd["id"]]["state"] == "learning" and after[name["id"]]["status"] == "due"
    frozen.advance(days=1)
    tomorrow = owner_api.get(f"/courses/{course}/facts/round").json()["items"]
    assert [i["fact_id"] for i in tomorrow] == [name["id"], fwd["id"]]  # the most overdue first; the reverse waits

    history = [h for h in owner_api.get("/history").json() if h["type"] == "facts.created"]
    assert [(h["text"], h["detail"], h["label"]) for h in history] == [
        ("Facts added", "3 facts by your assistant", "Networks")
    ]


def test_the_learner_adds_changes_removes_and_restores_facts(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    course, _, _ = _course_with_sections(owner_api, conn)
    other, other_ids = course_with_concepts(owner_api, conn, ["Elsewhere"], title="Statistics")
    wrong_concept = {"prompt": "Q?", "answer": "A", "concept_id": other_ids["Elsewhere"]}
    r = owner_api.post(f"/courses/{course}/facts", {"facts": [wrong_concept]})
    assert r.status_code == 422 and r.json()["code"] == "unknown_concept"
    fact = {
        "prompt": "Port of SSH?",
        "answer": "22",
        "reverse": {"prompt": "Which protocol uses port 22?", "answer": "SSH", "accepted": ["Secure Shell", "SSH"]},
    }
    created = owner_api.post(f"/courses/{course}/facts", {"facts": [fact]}).json()["created"]
    frozen.advance(minutes=1)
    assert [c["created_by"] for c in created] == ["learner", "learner"]
    assert created[1]["accepted"] == ["Secure Shell"]  # the answer itself is not repeated
    assert owner_api.get(f"/courses/{other}/facts").json()["items"] == []

    changed = owner_api.patch(f"/facts/{created[0]['id']}", {"answer": "TCP 22", "group": "Ports"})
    assert changed.status_code == 200 and changed.json()["answer"] == "TCP 22" and changed.json()["group"] == "Ports"
    frozen.advance(minutes=1)
    assert owner_api.client.delete(f"/api/v1/facts/{created[0]['id']}").status_code == 403  # no CSRF token
    gone = owner_api.client.delete(f"/api/v1/facts/{created[0]['id']}", headers=owner_api.headers())
    assert gone.status_code == 200 and gone.json()["deleted_at"] is not None
    assert [f["id"] for f in _facts(owner_api, course)["items"]] == [created[1]["id"]]
    assert _answer(owner_api, created[0]["id"], "22").status_code == 404
    deleted = [i for i in owner_api.get("/deleted").json()["items"] if i["type"] == "fact"]
    assert [(i["id"], i["title"], i["course_title"], i["answer"]) for i in deleted] == [
        (created[0]["id"], "Port of SSH?", "Networks", "TCP 22")
    ]
    frozen.advance(days=29)
    assert owner_api.post(f"/facts/{created[0]['id']}/restore").status_code == 200
    assert len(_facts(owner_api, course)["items"]) == 2
    frozen.advance(minutes=1)
    owner_api.client.delete(f"/api/v1/facts/{created[0]['id']}", headers=owner_api.headers())
    frozen.advance(days=31)
    late = owner_api.post(f"/facts/{created[0]['id']}/restore")
    assert late.status_code == 409 and late.json()["code"] == "restore_period_over"
    texts = [h["text"] for h in owner_api.get("/history").json() if h["type"].startswith("fact")]
    assert texts == ["Fact removed", "Fact restored", "Fact removed", "Fact changed", "Facts added"]


def test_the_pace_offer_before_an_exam_is_the_learners_choice(
    owner_api: Api, conn: ConnectorApi, frozen: FrozenClock
) -> None:
    course, _, _ = _course_with_sections(owner_api, conn)
    facts = [{"prompt": f"Term {n}?", "answer": f"Meaning {n}"} for n in range(40)]
    assert conn.post("/facts", {"course_id": course, "facts": facts}).status_code == 201
    exam = target(conn, course, "1. kolokvij", "2026-11-24", [])  # 19 Nov today: 5 days left
    pace = _facts(owner_api, course)["summary"]["pace"]
    assert pace | {"exam": None} == {
        "per_day": 15,
        "base_per_day": 15,
        "boost_until": None,
        "enough": False,
        "suggested": 20,  # 40 new facts over 2 days, so each still comes up on 3 days before the exam
        "until": "2026-11-24",
        "exam": None,
    }
    assert pace["exam"] == {"target_id": exam["id"], "name": "1. kolokvij", "date": "2026-11-24"}
    assert len(owner_api.get(f"/courses/{course}/facts/round").json()["items"]) == 15  # nothing changes unasked

    bad = owner_api.post(f"/courses/{course}/facts/pace", {"boost_per_day": 20})
    assert bad.status_code == 422 and bad.json()["code"] == "facts_pace_until"
    accepted = owner_api.post(f"/courses/{course}/facts/pace", {"boost_per_day": 20, "boost_until": "2026-11-24"})
    assert accepted.json()["pace"] | {"exam": None} == {
        "per_day": 20,
        "base_per_day": 15,
        "boost_until": "2026-11-24",
        "enough": True,
        "suggested": None,
        "until": None,
        "exam": None,
    }
    items = owner_api.get(f"/courses/{course}/facts/round").json()["items"]
    assert len(items) == 20 and all(i["new"] for i in items)
    for i in items[:3]:
        _answer(owner_api, i["fact_id"], "Meaning")
    assert _facts(owner_api, course)["summary"]["new_today"] == 17  # 3 introduced today
    frozen.advance(days=6)  # after the exam the boost ends by itself
    assert _facts(owner_api, course)["summary"]["pace"]["per_day"] == 15
    history = [h for h in owner_api.get("/history").json() if h["type"] == "facts.pace"]
    assert [h["detail"] for h in history] == ["15 a day, 20 a day until 2026-11-24"]


def test_the_learner_sets_new_facts_a_day_or_no_limit(owner_api: Api, conn: ConnectorApi, frozen: FrozenClock) -> None:
    """2026-11-30: 1-200 a day or no limit, per course; an accepted exam boost stays when only the number changes; a
    round still has at most 30 facts, and a fact right only on its first day stays learning."""
    course, _, _ = _course_with_sections(owner_api, conn)
    facts = [{"prompt": f"Term {n}?", "answer": f"Meaning {n}"} for n in range(40)]
    assert conn.post("/facts", {"course_id": course, "facts": facts}).status_code == 201

    def pace(body: dict[str, Any]) -> Any:
        return owner_api.post(f"/courses/{course}/facts/pace", body)

    assert pace({"per_day": 201}).status_code == 422
    assert pace({"per_day": 20, "no_limit": True}).json()["code"] == "facts_pace_conflict"
    assert pace({"per_day": 25}).json()["pace"]["per_day"] == 25
    assert len(owner_api.get(f"/courses/{course}/facts/round").json()["items"]) == 25

    # An accepted boost stays when only the learner's own number changes.
    pace({"boost_per_day": 35, "boost_until": "2026-11-24"})
    kept = pace({"per_day": 10}).json()["pace"]
    assert (kept["per_day"], kept["base_per_day"], kept["boost_until"]) == (35, 10, "2026-11-24")

    unlimited = pace({"no_limit": True}).json()
    assert unlimited["pace"] | {"exam": None} == {
        "per_day": None,
        "base_per_day": None,
        "boost_until": None,
        "enough": True,
        "suggested": None,
        "until": None,
        "exam": None,
    }
    assert unlimited["new_today"] == 40
    assert pace({"boost_per_day": 20, "boost_until": "2026-11-24"}).json()["code"] == "facts_no_limit"
    first = owner_api.get(f"/courses/{course}/facts/round").json()["items"]
    assert len(first) == 30 and all(i["new"] for i in first)

    # Right on the day it was learnt: learning; right again on a later day: recalled.
    learnt = first[0]["fact_id"]
    assert _answer(owner_api, learnt, "Meaning 0").json()["passed"] is True
    state = {f["id"]: f["state"] for f in _facts(owner_api, course)["items"]}
    assert state[learnt] == "learning" and _facts(owner_api, course)["summary"]["recalled"] == 0
    frozen.advance(days=3)
    _answer(owner_api, learnt, "Meaning 0")
    assert {f["id"]: f["state"] for f in _facts(owner_api, course)["items"]}[learnt] == "recalled"

    history = [h["detail"] for h in owner_api.get("/history").json() if h["type"] == "facts.pace"]
    # The clock is frozen, so these entries share a timestamp and their order is not fixed.
    assert "no limit on new facts a day" in history and "25 a day" in history
