"""What the access log may hold of an address (2027-01-01).

The web app and the connector send what a learner searches for in the request's body, and a summary link carries its
title and pages after ``#``, which a browser never sends. Older connectors, links and bookmarks still put them in the
address; their words are dropped here. A proxy in front keeps its own log, which RecallSpring cannot change.
"""

from __future__ import annotations

import logging
import re

# q: a search; title, covered: a summary link. The names stay, so the operator still sees what was asked for.
_WORDS = re.compile(r"(?<=[?&])(q|title|covered)=[^&]*")


class RedactWords(logging.Filter):
    """Keep the learner's words out of uvicorn's access log (its arguments: address, method, path, version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            record.args = (*args[:2], _WORDS.sub(r"\1=[redacted]", args[2]), *args[3:])
        return True
