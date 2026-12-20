"""Names for files and folders made from the learner's own words: an export, a copy in the cloud folder, a saved
download."""

from __future__ import annotations

import re
import unicodedata

_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str | None, fallback: str = "untitled", limit: int = 120) -> str:
    """A file or folder name that works on Windows, macOS and Linux; the learner's words otherwise kept."""
    text = unicodedata.normalize("NFC", name or "")
    text = "".join(" " if unicodedata.category(c)[0] == "C" else c for c in text)
    text = re.sub(r'[<>:"/\\|?*]', "-", text)
    text = re.sub(r"\s+", " ", text).strip().strip(". ")
    if not text:
        text = fallback
    if text.split(".")[0].upper() in _RESERVED:
        text = f"_{text}"
    if len(text) > limit:
        stem, dot, ext = text.rpartition(".")
        text = f"{stem[: limit - len(ext) - 1]}.{ext}" if dot and 0 < len(ext) <= 10 else text[:limit]
    return text


class Names:
    """Unique paths inside the ZIP (case-insensitive, as on Windows); a repeat becomes "name (2).ext"."""

    def __init__(self) -> None:
        self.used: set[str] = set()
        self.last: dict[str, int] = {}  # the number a repeated name got last, so that thousands of repeats stay quick

    def take(self, folder: str, name: str) -> str:
        stem, dot, ext = name.rpartition(".")
        if not dot or not stem:
            stem, ext = name, ""
        first = f"{folder}/{name}".casefold()
        candidate, n = name, self.last.get(first, 1)
        while f"{folder}/{candidate}".casefold() in self.used:
            n += 1
            candidate = f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})"
        self.last[first] = n
        path = f"{folder}/{candidate}"
        self.used.add(path.casefold())
        return path
