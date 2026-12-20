"""History says everything in words (2026-12-20): every kind of entry the code writes has a text."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import recallspring_api
from recallspring_api.services.history_text import BY_OPERATOR_TEXT, EVENT_TEXT, event_text

CODE = re.compile(r"^[a-z_]+\.[a-z_]+$")


def _written() -> set[str]:
    """The kinds given as ``event_type=`` or ``action=`` anywhere, and to the small helpers that pass them on."""
    found: set[str] = set()
    for path in Path(recallspring_api.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            values = [k.value for k in node.keywords if k.arg in ("event_type", "action")]
            if name in ("_record", "_audit", "_log"):
                values += node.args
            for value in values:
                found |= {
                    c.value
                    for c in ast.walk(value)
                    if isinstance(c, ast.Constant) and isinstance(c.value, str) and CODE.match(c.value)
                }
    return found


def test_every_kind_of_entry_has_words() -> None:
    written = _written()
    assert len(written) > 150  # the search still finds them
    named = set(EVENT_TEXT) | set(BY_OPERATOR_TEXT)
    # "source.chapters_" is the start of several kinds (an f-string): words for at least one of them
    assert sorted(w for w in written if not any(n.startswith(w) if w[-1] in "_." else n == w for n in named)) == []


def test_a_kind_without_words_is_still_readable() -> None:
    assert event_text("source.deleted") == "Material deleted"
    assert event_text("new_thing.was_added") == "New thing was added"
    assert event_text("account.suspended", by_operator=True) == "The operator suspended your account"
