"""The learner's words stay out of the access log (2027-01-01)."""

from __future__ import annotations

import logging

import pytest

from recallspring_api.access_log import RedactWords

from .conftest import Api


def logged(path: str) -> str:
    args = ("127.0.0.1:5000", "GET", path, "1.1", 200)
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None)
    assert RedactWords().filter(record)
    return record.getMessage()


@pytest.mark.parametrize(
    ("path", "kept"),
    [
        ("/api/v1/connector/sources/search?q=secret%20words&limit=5", "/sources/search?q=[redacted]&limit=5"),
        ("/simulations?view=answers&q=secret+words", "/simulations?view=answers&q=[redacted]"),
        ("/summary?course=k1&title=secret&covered=p.+2", "/summary?course=k1&title=[redacted]&covered=[redacted]"),
        ("/api/v1/reviews/due?horizon_days=2&seq=7", "/reviews/due?horizon_days=2&seq=7"),
        ("/api/v1/courses", "/api/v1/courses"),
    ],
)
def test_words_in_an_address_are_not_logged(path: str, kept: str) -> None:
    line = logged(path)
    assert kept in line and "secret" not in line


def test_the_filter_is_on_the_servers_access_log(client: object) -> None:
    assert any(isinstance(f, RedactWords) for f in logging.getLogger("uvicorn.access").filters)


def test_the_web_app_cannot_search_in_the_address(owner_api: Api) -> None:
    """No way back to an address with the words in it: the old reads are gone, and a search needs the CSRF token."""
    for path in ("/results/simulations", "/results/answers"):
        assert owner_api.get(path, q="secret").status_code in (404, 405)
        refused = owner_api.client.post(f"/api/v1{path}", json={"query": "secret"})
        assert refused.status_code == 403 and refused.json()["code"] == "csrf_failed"
    assert owner_api.get("/sources/search", q="secret").status_code in (404, 405, 422)  # read as a source's id
