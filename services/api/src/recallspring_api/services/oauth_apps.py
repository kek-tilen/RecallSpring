"""The operator's view of apps that sign in (OG6, 2026-12-10; migration 0073).

Settings › Server › Apps that sign in, and the ``recallspring oauth-apps`` commands. Apps are grouped by the assistant
behind a known return address (Claude, ChatGPT), Claude Code, apps on learners' computers, and otherwise by return
host. For each: how many learners have a running sign-in (a number, never who), registrations, the last sign-in.
The operator can end an app's sign-ins, block one app (its client_id), and block a return host (no app may register
or sign in with it). Known assistants are never blocked as a whole or by host here: that would be a server setting,
not a click; their single registrations can be. Every action ends the affected sign-ins at once and is audited.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import exists, select

from .. import clock
from ..errors import ApiError
from ..models import OAuthBlockedHost, OAuthClient, OAuthGrant, OAuthToken
from . import oauth
from .events import audit

SHOWN_PER_GROUP = 50
_HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
_TITLES = {
    "claude": "Claude",
    "chatgpt": "ChatGPT",
    "claude_code": "Claude Code",
    "local": "Apps on learners' computers",
}


def _group_of(client: OAuthClient) -> tuple[str, str]:
    """(key, host) of the client's group."""
    if client.client_id == oauth.CLAUDE_CODE_CLIENT:
        return "claude_code", ""
    uris = [str(u) for u in client.redirect_uris]
    known = {oauth.known_callback(u) for u in uris}
    if len(known) == 1 and (label := next(iter(known))) is not None:
        return label, oauth.return_host(uris[0])
    hosts = sorted({h for u in uris if (h := oauth.return_host(u))})
    if not hosts:
        return "local", ""
    return f"host:{hosts[0]}", hosts[0]


def _running() -> Any:
    """Sign-ins that still work (as oauth.running_grants, for every learner)."""
    live = exists().where(
        OAuthToken.grant_id == OAuthGrant.id,
        OAuthToken.kind == "refresh",
        OAuthToken.used_at.is_(None),
        OAuthToken.expires_at > clock.now(),
    )
    return (OAuthGrant.ended_at.is_(None), OAuthGrant.resource == oauth.resource(), live)


def _short(client_id: str) -> str:
    if client_id.startswith("https://"):
        return client_id
    return client_id if len(client_id) <= 14 else f"{client_id[:8]}…{client_id[-4:]}"


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


def view(db: Any, limit: int | None = SHOWN_PER_GROUP) -> dict[str, Any]:
    """The page's data; ``limit``: registrations shown per group (None: all, for the command line)."""
    clients = db.scalars(select(OAuthClient)).all()
    learners: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    last: dict[uuid.UUID, datetime] = {}
    by_assistant: dict[uuid.UUID, dict[str, set[uuid.UUID]]] = defaultdict(lambda: defaultdict(set))
    if oauth.enabled():
        for client_row_id, user_id, used, assistant in db.execute(
            select(OAuthGrant.client_row_id, OAuthGrant.user_id, OAuthGrant.last_used_at, OAuthGrant.assistant).where(
                *_running()
            )
        ):
            learners[client_row_id].add(user_id)
            by_assistant[client_row_id][assistant].add(user_id)
            if used and (client_row_id not in last or used > last[client_row_id]):
                last[client_row_id] = used
    blocked_hosts = db.scalars(select(OAuthBlockedHost).order_by(OAuthBlockedHost.created_at)).all()
    groups: dict[str, dict[str, Any]] = {}
    for c in clients:
        key, host = _group_of(c)
        g = groups.setdefault(
            key,
            {
                "key": key,
                "title": _TITLES.get(key) or f"An app calling itself {c.client_name}",
                "known": key in ("claude", "chatgpt", "claude_code"),
                "host": host,
                "on_learners_computers": key in ("claude_code", "local"),
                "registrations": 0,
                "learner_ids": set(),
                "assistant_ids": defaultdict(set),
                "last_sign_in_at": None,
                "host_blocked": bool(host) and oauth.blocked_host(db, f"https://{host}/") is not None,
                "clients": [],
            },
        )
        g["registrations"] += 1
        g["learner_ids"] |= learners.get(c.id, set())
        for assistant, ids in by_assistant.get(c.id, {}).items():
            g["assistant_ids"][assistant] |= ids
        started = max((d for d in (c.last_used_at, last.get(c.id)) if d), default=None)
        if started and (g["last_sign_in_at"] is None or started > g["last_sign_in_at"]):
            g["last_sign_in_at"] = started
        g["clients"].append(
            {
                "id": str(c.id),
                "client_id": _short(c.client_id),
                "name": c.client_name,
                "kind": c.kind,
                "created_at": _iso(c.created_at),
                "last_sign_in_at": _iso(started),
                "learners": len(learners.get(c.id, set())),
                "blocked": c.blocked_at is not None,
            }
        )
    out = []
    for g in groups.values():
        g["clients"].sort(key=lambda x: (x["last_sign_in_at"] or "", x["created_at"] or ""), reverse=True)
        g["blocked"] = g["host_blocked"] or all(x["blocked"] for x in g["clients"])
        # learners per assistant (codex, antigravity, other...): which assistants use the learners' computers
        g["assistants"] = {a: len(ids) for a, ids in sorted(g.pop("assistant_ids").items())}
        g["more"] = max(0, len(g["clients"]) - limit) if limit is not None else 0
        g["clients"] = g["clients"][:limit] if limit is not None else g["clients"]
        g["learners"] = len(g.pop("learner_ids"))
        g["last_sign_in_at"] = _iso(g["last_sign_in_at"])
        out.append(g)
    order = {"claude": 0, "chatgpt": 1, "claude_code": 2, "local": 3}
    out.sort(key=lambda g: (order.get(g["key"], 4), g["blocked"], -g["learners"], g["title"].lower()))
    return {
        "offered": oauth.enabled(),
        "groups": out,
        "blocked_hosts": [
            {"host": h.host, "created_at": _iso(h.created_at), "by": "operator" if h.created_by else "command line"}
            for h in blocked_hosts
        ],
        "protected_hosts": list(oauth.PROTECTED_HOSTS),
    }


# ---------------------------------------------------------------- actions


def _clients_in(db: Any, key: str) -> list[OAuthClient]:
    found = [c for c in db.scalars(select(OAuthClient)).all() if _group_of(c)[0] == key]
    if not found:
        raise ApiError(404, "not_found", "No such app.")
    return found


def _end_for(db: Any, client_ids: list[uuid.UUID], reason: str, request_id: str | None) -> int:
    grants = db.scalars(
        select(OAuthGrant.id).where(OAuthGrant.client_row_id.in_(client_ids), OAuthGrant.ended_at.is_(None))
    ).all()
    return sum(oauth.end_grant(db, gid, reason, request_id) for gid in grants)


def end_group(db: Any, operator_id: uuid.UUID | None, key: str, request_id: str | None) -> int:
    clients = _clients_in(db, key)
    ended = _end_for(db, [c.id for c in clients], "operator_ended", request_id)
    audit(
        db,
        actor_id=operator_id,
        action="oauth.app_ended",
        details={"group": key, "registrations": len(clients), "sign_ins": ended},
        request_id=request_id,
    )
    return ended


def _client(db: Any, client_row_id: uuid.UUID) -> OAuthClient:
    client = db.get(OAuthClient, client_row_id, with_for_update=True)
    if client is None:
        raise ApiError(404, "not_found", "No such app.")
    return client


def end_client(db: Any, operator_id: uuid.UUID | None, client_row_id: uuid.UUID, request_id: str | None) -> int:
    client = _client(db, client_row_id)
    ended = _end_for(db, [client.id], "operator_ended", request_id)
    audit(
        db,
        actor_id=operator_id,
        action="oauth.app_ended",
        target_type="oauth_client",
        target_id=client.id,
        details={"name": client.client_name, "sign_ins": ended},
        request_id=request_id,
    )
    return ended


def block_client(db: Any, operator_id: uuid.UUID | None, client_row_id: uuid.UUID, request_id: str | None) -> int:
    client = _client(db, client_row_id)
    ended = _end_for(db, [client.id], "app_blocked", request_id)
    if client.blocked_at is None:
        client.blocked_at = clock.now()
        audit(
            db,
            actor_id=operator_id,
            action="oauth.app_blocked",
            target_type="oauth_client",
            target_id=client.id,
            details={"name": client.client_name, "group": _group_of(client)[0], "sign_ins": ended},
            request_id=request_id,
        )
    return ended


def unblock_client(db: Any, operator_id: uuid.UUID | None, client_row_id: uuid.UUID, request_id: str | None) -> None:
    client = _client(db, client_row_id)
    if client.blocked_at is not None:
        client.blocked_at = None
        audit(
            db,
            actor_id=operator_id,
            action="oauth.app_unblocked",
            target_type="oauth_client",
            target_id=client.id,
            details={"name": client.client_name},
            request_id=request_id,
        )


def block_group(db: Any, operator_id: uuid.UUID | None, key: str, also_host: bool, request_id: str | None) -> int:
    """Block every app of an unknown group (``host:<host>``), and its return host when asked. Known assistants and
    the learners' computers are never blocked as a whole (one registration at a time instead)."""
    if not key.startswith("host:"):
        raise ApiError(400, "not_blockable", "Known assistants are not blocked as a whole; block one app instead.")
    ended = sum(block_client(db, operator_id, c.id, request_id) for c in _clients_in(db, key))
    if also_host:
        ended += block_host(db, operator_id, key.removeprefix("host:"), request_id)
    return ended


def unblock_group(db: Any, operator_id: uuid.UUID | None, key: str, request_id: str | None) -> None:
    """Unblock every app of a group, and its return host if that is blocked."""
    clients = _clients_in(db, key)
    for c in clients:
        unblock_client(db, operator_id, c.id, request_id)
    host = key.removeprefix("host:") if key.startswith("host:") else ""
    blocked = oauth.blocked_host(db, f"https://{host}/") if host else None
    if blocked:
        unblock_host(db, operator_id, blocked, request_id)


def clean_host(value: str) -> str:
    """A host name as the operator typed it (an address is reduced to its host), or 400."""
    text = value.strip().lower()
    if "://" in text:
        text = oauth.return_host(text) or ""
    text = text.rstrip(".")
    if not _HOST.fullmatch(text) or len(text) > 255:
        raise ApiError(400, "invalid_host", "Give a host name, for example example.org.")
    if any(text == p or text.endswith("." + p) or p.endswith("." + text) for p in oauth.PROTECTED_HOSTS):
        raise ApiError(
            400, "protected_host", "Claude's and ChatGPT's return addresses cannot be blocked; block one app instead."
        )
    return text


def block_host(db: Any, operator_id: uuid.UUID | None, value: str, request_id: str | None) -> int:
    host = clean_host(value)
    if db.get(OAuthBlockedHost, host) is None:
        db.add(OAuthBlockedHost(host=host, created_by=operator_id))
        db.flush()
    covered = [c.id for c in db.scalars(select(OAuthClient)).all() if oauth.client_blocked(db, c)]
    ended = _end_for(db, covered, "app_blocked", request_id)
    audit(
        db,
        actor_id=operator_id,
        action="oauth.host_blocked",
        details={"host": host, "sign_ins": ended},
        request_id=request_id,
    )
    return ended


def unblock_host(db: Any, operator_id: uuid.UUID | None, value: str, request_id: str | None) -> None:
    host = value.strip().lower().rstrip(".")
    row = db.get(OAuthBlockedHost, host)
    if row is None:
        raise ApiError(404, "not_found", "That host is not blocked.")
    db.delete(row)
    audit(db, actor_id=operator_id, action="oauth.host_unblocked", details={"host": host}, request_id=request_id)


def find_client_row(db: Any, value: str) -> OAuthClient | None:
    """For the command line: a client by its full client_id, or by the short form the list shows."""
    exact = db.scalar(select(OAuthClient).where(OAuthClient.client_id == value))
    if exact is not None:
        return exact
    if "…" in value:
        head, tail = value.split("…", 1)
        rows = db.scalars(
            select(OAuthClient).where(OAuthClient.client_id.startswith(head), OAuthClient.client_id.endswith(tail))
        ).all()
        return rows[0] if len(rows) == 1 else None
    return None


def alert_if_unknown(client_id: str) -> None:
    """After a code exchange (OG6): tell the operator's phone when an app RecallSpring does not know signed a learner
    in, once per return host (services/alerts.py). Runs after the answer was sent; never raises, names no learner."""
    from ..db import new_session
    from . import alerts

    try:
        with new_session() as db:
            client = db.scalar(select(OAuthClient).where(OAuthClient.client_id == client_id))
            if client is None:
                return
            key, host = _group_of(client)
            name = client.client_name[:60]
        if key.startswith("host:"):
            alerts.send("unknown_app", once_for=host, name=name, host=host)
    except Exception:  # noqa: BLE001 - an alert never breaks a sign-in
        logging.getLogger(__name__).exception("unknown-app alert failed")
