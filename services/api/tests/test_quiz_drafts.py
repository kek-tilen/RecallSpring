"""Simulation drafts are never overwritten by a page that has not seen them (2026-11-29).

A page could open from an older copy of the simulation and save its answers over the ones saved since; the web form
now names the revision its draft was built on, and the server refuses a save over a newer draft.
"""

from __future__ import annotations

from .conftest import Api, ConnectorApi
from .test_planning_and_simulations import course_with_concepts, make_quiz


def test_a_draft_built_on_an_older_revision_is_refused_with_the_saved_one(owner_api: Api, conn: ConnectorApi) -> None:
    course, ids = course_with_concepts(owner_api, conn, ["Nmap"], known=True)
    qid = make_quiz(conn, course, ids["Nmap"])["quiz_id"]
    q = [i["question_id"] for i in conn.post(f"/quizzes/{qid}/open").json()["items"]]
    rev = owner_api.get(f"/quizzes/{qid}").json()["draft_revision"]

    first = owner_api.post(
        f"/quizzes/{qid}/draft", {"answers": [{"question_id": q[0], "option": "A"}], "base_revision": rev}
    )
    assert first.status_code == 200, first.text
    assert first.json()["revision"] == rev + 1
    assert owner_api.get(f"/quizzes/{qid}").json()["draft_revision"] == rev + 1

    # the same page again, still on the older revision: refused, with what is saved
    stale = owner_api.post(
        f"/quizzes/{qid}/draft", {"answers": [{"question_id": q[1], "option": "B"}], "base_revision": rev}
    )
    assert stale.status_code == 409, stale.text
    body = stale.json()
    assert body["code"] == "draft_changed"
    assert body["details"]["revision"] == rev + 1
    assert body["details"]["draft"][q[0]]["option"] == "A"
    assert set(owner_api.get(f"/quizzes/{qid}").json()["draft"]) == {q[0]}

    # built on the saved revision: accepted
    both = [{"question_id": q[0], "option": "A"}, {"question_id": q[1], "option": "B"}]
    merged = owner_api.post(f"/quizzes/{qid}/draft", {"answers": both, "base_revision": rev + 1})
    assert merged.status_code == 200, merged.text
    assert set(owner_api.get(f"/quizzes/{qid}").json()["draft"]) == {q[0], q[1]}

    # without a revision (the assistant's form) the draft is replaced as before
    only_third = [{"question_id": q[2], "text": "No reply."}]
    assert conn.post(f"/quizzes/{qid}/draft", {"answers": only_third}).status_code == 200
    assert set(conn.get(f"/quizzes/{qid}").json()["draft"]) == {q[2]}
