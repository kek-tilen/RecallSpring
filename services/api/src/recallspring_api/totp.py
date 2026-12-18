"""Codes of an authenticator app: TOTP (RFC 6238) as every app makes them, SHA-1, six digits, 30 seconds.

SHA-1 is not a weakness here (HMAC does not need collision resistance), and many apps ignore the other choices. Checked
against the examples of RFC 4226 and RFC 6238 in tests/test_second_step.py.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime
from urllib.parse import quote, urlencode

import segno

SECONDS = 30
DIGITS = 6
WINDOW = 1  # one code earlier and one later: the phone's clock may be a little off
SECRET_BYTES = 20  # what RFC 4226 recommends


def new_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def typed(secret: bytes) -> str:
    """The secret as an app takes it by hand: base32 without padding."""
    return base64.b32encode(secret).decode("ascii").rstrip("=")


def code(secret: bytes, step: int, digits: int = DIGITS) -> str:
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[at : at + 4])[0] & 0x7FFFFFFF
    return f"{number % 10**digits:0{digits}d}"


def step_at(now: datetime) -> int:
    return int(now.timestamp()) // SECONDS


def match(secret: bytes, given: str, now: datetime) -> int | None:
    """The 30 seconds ``given`` belongs to, or None. The caller refuses one that is not later than the last used."""
    current, found = step_at(now), None
    for step in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(code(secret, step), given):
            found = step
    return found


def uri(secret: bytes, account: str, issuer: str = "RecallSpring") -> str:
    label = quote(f"{issuer}:{account}", safe="")
    query = {"secret": typed(secret), "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": SECONDS}
    return f"otpauth://totp/{label}?{urlencode(query)}"


def qr(content: str) -> list[str]:
    """The QR code as rows of 0 and 1, drawn by the page itself: no image and no markup leaves the server."""
    return ["".join("1" if dot else "0" for dot in row) for row in segno.make(content, error="m", micro=False).matrix]
