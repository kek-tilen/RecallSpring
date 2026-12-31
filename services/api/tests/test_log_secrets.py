"""Addresses that are secrets themselves (an ntfy topic, a signed storage address) stay out of the log (2026-12-31)."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import httpx
import pytest

from recallspring_api import runtime

SECRET = "https://push.example.org/secret-topic?sig=secret-signature"


@pytest.fixture(autouse=True)
def levels() -> Iterator[None]:
    names = ("", "httpx", "httpcore")
    before = {n: logging.getLogger(n).level for n in names}
    for n in names:
        logging.getLogger(n).setLevel(logging.INFO)
    yield
    for n, level in before.items():
        logging.getLogger(n).setLevel(level)


def _ask() -> None:
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as c:
        c.post(SECRET)


def test_requests_are_logged_with_their_address_unless_quietened(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    _ask()
    assert "secret-topic" in caplog.text  # what httpx does on its own
    caplog.clear()
    runtime.quiet_http_clients()
    _ask()
    assert "secret" not in caplog.text


def test_the_server_starts_with_them_quietened(monkeypatch: pytest.MonkeyPatch) -> None:
    from recallspring_api import main

    main.create_app()
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
