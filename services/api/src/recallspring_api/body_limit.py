"""Request bodies are bounded before they are read (2026-12-06).

FastAPI reads a request's whole body (a multipart file part goes to a temporary file) before any route dependency
checks who is asking, so without this an anonymous request could fill the temp space or the API's memory. Here,
before the route runs:

- a body larger than the route class allows is refused at once (``413 body_too_large``): uploads up to the file
  limit, imports and ZIPs up to the import limit, everything else up to ``RS_MAX_JSON_BODY_BYTES``;
- a body larger than a few KB (or of unknown length) needs a valid session, connector token or transcriber token
  first (``401 not_authenticated``); sign-in and first-run bodies are small;
- bytes are counted as they arrive, so a body longer than it said (or of unknown length) is cut off with the same
  413, also when the route was already reading it (2026-12-08: no 500 and no traceback);
- an assistant's own sign-in requests (``/oauth/token``, ``/oauth/revoke``, ``/oauth/register``) come without a
  session by nature: they may have any framing, and are bounded at the anonymous size instead (2026-12-07).

The reverse proxy should cap bodies too (docs/install-linux-server.md); this is the API's own guard.
"""

from __future__ import annotations

import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from starlette import formparsers
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import Settings, get_settings
from .errors import error_body

MULTIPART_OVERHEAD = 64 * 1024
UPLOADS = re.compile(r"^/api/v1(/connector)?/sources$")
IMPORTS = re.compile(r"^/api/v1(/connector)?/(sources/zip|imports/anki|imports/chatgpt)$")
SIGN_IN = re.compile(r"^/oauth/(token|revoke|register)$")


def spool_uploads_to(folder: Path) -> None:
    """Uploaded file parts spool to ``folder`` (next to the stored files) instead of the system temp folder; only
    the multipart parser is pointed there, the rest of the process keeps its temp folder."""
    folder.mkdir(parents=True, exist_ok=True)

    class Spool(tempfile.SpooledTemporaryFile):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("dir", str(folder))
            super().__init__(*args, **kwargs)

    formparsers.SpooledTemporaryFile = Spool  # type: ignore[attr-defined, misc]


class BodyTooLarge(HTTPException):
    """Raised while the body arrives; FastAPI passes HTTP errors through its body parsing unchanged."""

    code = "body_too_large"

    def __init__(self, limit: int) -> None:
        super().__init__(413, f"The request is larger than {size(limit)}.")


def size(limit: int) -> str:
    """``64 KB``, ``1 MB``: whole units, as the limit is shown to whoever sent too much."""
    return f"{limit // 1024**2} MB" if limit >= 1024**2 else f"{max(1, limit // 1024)} KB"


def _too_large(exc: BaseException) -> bool:
    """BodyTooLarge, or a group of errors from a task (anyio) that holds one."""
    if isinstance(exc, BodyTooLarge):
        return True
    return isinstance(exc, BaseExceptionGroup) and any(_too_large(e) for e in exc.exceptions)


def body_limit(path: str, settings: Settings) -> int:
    if SIGN_IN.match(path):
        return settings.anonymous_body_bytes
    if UPLOADS.match(path):
        return settings.max_upload_bytes + MULTIPART_OVERHEAD
    if IMPORTS.match(path):
        return settings.max_import_bytes + MULTIPART_OVERHEAD
    return settings.max_json_body_bytes


def _signed_in(headers: dict[bytes, bytes]) -> bool:
    """Whether the request carries a session, connector token, signed-in assistant's token or transcriber token that
    is valid now."""
    from sqlalchemy import select

    from .db import new_session
    from .models import ConnectorToken
    from .security import SESSION_COOKIE, find_active_session, sha256_hex
    from .services import transcription

    auth = headers.get(b"authorization", b"").decode("latin-1")
    cookies = headers.get(b"cookie", b"").decode("latin-1")
    session = next(
        (v for k, _, v in (c.strip().partition("=") for c in cookies.split(";")) if k == SESSION_COOKIE), None
    )
    with new_session() as db:
        if session and find_active_session(db, session) is not None:
            return True
        if auth.startswith("Bearer "):
            token = auth[7:].strip()
            if token.startswith(transcription.TOKEN_PREFIX):
                try:
                    transcription.node_for_token(db, token)
                    return True
                except Exception:  # noqa: BLE001 - not valid: refused below
                    return False
            from .connector_auth import refused_recently, remember_refused

            digest = sha256_hex(token)
            if refused_recently(digest):
                return False
            if token.startswith("rso_"):  # an assistant that signed in (OAuth, ADR-016 §9)
                from .services import oauth

                if oauth.check_access(db, token) is None:
                    remember_refused(digest)
                    return False
                return True
            row = db.scalar(select(ConnectorToken).where(ConnectorToken.token_hash == digest))
            if row is None or row.revoked_at is not None:
                remember_refused(digest)
                return False
            return True
    return False


async def _refuse(scope: Scope, receive: Receive, send: Send, status: int, code: str, message: str) -> None:
    """Refused before the request id is set (this runs first): it gets one of its own, like every other answer."""
    rid = str(uuid.uuid4())
    body = {**error_body(code, message), "request_id": rid}
    await JSONResponse(body, status_code=status, headers={"X-Request-ID": rid})(scope, receive, send)


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        limit = body_limit(scope["path"], settings)
        headers: dict[bytes, Any] = dict(scope["headers"])
        raw = headers.get(b"content-length", b"")
        declared = int(raw) if raw.isdigit() else None
        if declared is not None and declared > limit:
            await _refuse(scope, receive, send, 413, "body_too_large", str(BodyTooLarge(limit).detail))
            return
        if (
            (declared is None or declared > settings.anonymous_body_bytes)
            and not SIGN_IN.match(scope["path"])
            and not await run_in_threadpool(_signed_in, headers)
        ):
            await _refuse(scope, receive, send, 401, "not_authenticated", "Sign in first.")
            return
        received = 0
        answered = False

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge(limit)
            return message

        async def watched(message: Message) -> None:
            nonlocal answered
            if message["type"] == "http.response.start":
                answered = True
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except BaseException as exc:
            if answered or not _too_large(exc):
                raise
            await _refuse(scope, receive, send, 413, "body_too_large", str(BodyTooLarge(limit).detail))
