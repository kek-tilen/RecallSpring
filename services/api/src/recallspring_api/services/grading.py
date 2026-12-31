"""Grading in the app with the learner's own key (2026-11-29, docs/04 → Grading in the app).

What it guarantees:

* The answer is saved before any model sees it (the attempt exists before ``evaluate`` can run).
* A call is sent only while the month's spending plus the largest cost this call can have stays within the learner's
  monthly limit; the reservation is written in the same transaction that claims the answer, under a lock on the
  settings row, so two calls at once cannot pass the limit together.
* Nothing ever switches to another model or provider. A failure leaves the answer waiting, with a short reason.
* Several connections (2026-11-29): each has its own address and key file and its own models; they share one monthly
  limit and one way of grading. The settings row still names the default model and its connection, and
  ``grading-<user>.age`` holds that connection's key, so the previous version keeps working after a rollback.
* Only answers typed in RecallSpring's own pages (``captured_via = app_ui``) are graded on save; answers given in a
  conversation with an assistant stay with that assistant. Answers with photos wait for an assistant for now.
* The ledger keeps tokens and cost, never text; the audit keeps the settings changes and each call's outcome.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import clock
from ..ai import anthropic_api, keys, openai_compat
from ..ai.mock import MockProvider
from ..ai.provider import (
    LLMProvider,
    ProviderBusy,
    ProviderError,
    ProviderUnavailable,
    SourceExcerpt,
    StructuredRequest,
    Usage,
)
from ..ai.tasks import (
    EVALUATION_PROMPT_VERSION,
    assessment_output_schema,
    build_evaluation_request,
    validate_assessment,
)
from ..config import get_settings
from ..db import new_session
from ..deps import WriteCtx, commit_with_response, replay_if_seen
from ..errors import ApiError
from ..models import (
    AiGradingConnection,
    AiGradingModel,
    AiGradingSettings,
    AiUsageLedger,
    Assessment,
    Attempt,
    Question,
    User,
)
from . import attempts as attempt_svc
from .events import audit, learning_event
from .ownership import owned
from .reviews import concept_ids_for_question, effective_assessment, recompute
from .sources import parse_refs, sections_in_course

log = logging.getLogger(__name__)

MODES = ("right_away", "when_asked", "assistant")
RUBRIC_VERSION = f"app-{EVALUATION_PROMPT_VERSION}"
# Pauses before the two retries of a busy or unreachable provider (tests set them to 0).
RETRY_DELAYS: tuple[float, ...] = (2.0, 6.0)
# Rough characters per token, kept low on purpose: the reservation must never be smaller than the real cost.
CHARS_PER_TOKEN = 2.0
CENT = Decimal("0.01")  # the limit is kept in whole cents
# Several models (2026-11-29): at most this many per learner, in all; the harder-question rule applies from this
# Bloom level. Several connections (2026-11-29): at most this many per learner.
MAX_MODELS = 10
MAX_CONNECTIONS = 5
HARDER_FROM_LEVEL = 4
# For the "about N cents" line before anything was graded: a typical grading call.
TYPICAL_IN_TOKENS, TYPICAL_OUT_TOKENS = 3000, 1200

# List prices in USD per million tokens (input, output), as the providers published them; matched against the model
# the provider reports (longest prefix wins). Only a starting value: the learner sees and can correct it, and a model
# not listed here needs a price before it can be saved. Azure prices can differ by region and deployment type.
PRICES: dict[str, tuple[float, float]] = {
    "gpt-5": (1.25, 10.0),
    "gpt-5-mini": (0.25, 2.0),
    "gpt-5-nano": (0.05, 0.40),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o": (2.50, 10.0),
    "gpt-4o-mini": (0.15, 0.60),
    # Anthropic's list prices (Claude in Microsoft Foundry bills the same rates); Haiku 5.5 up to 100K input tokens.
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
}

PROVIDERS = openai_compat.PROVIDERS + anthropic_api.PROVIDERS
# The providers on a server for many unrelated learners (ADR-016 §8, 2026-12-07): no free address there.
CLOUD_PROVIDERS = ("anthropic_api", "foundry_anthropic", "azure_openai", "openai")
NOT_OFFERED = "Not offered on this server: remove it or choose another provider."


def offered_providers() -> tuple[str, ...]:
    return CLOUD_PROVIDERS if get_settings().deployment == "cloud" else PROVIDERS


def offered(provider: str | None) -> bool:
    return provider in offered_providers()


def _check_offered(provider: str | None) -> None:
    if not offered(provider):
        raise ApiError(422, "grading_provider_not_offered", NOT_OFFERED)


def _allow_private() -> bool:
    """A model on the server's own network: only on a server of one's own that allows it."""
    s = get_settings()
    return s.grading_allow_private_urls and s.deployment != "cloud"


# What the learner reads for each failure (the same line in Settings and wherever grading is offered).
REASONS = {
    "grading_limit_reached": "Monthly limit reached. Your answer is saved and waits for a grade.",
    "ai_key_rejected": "The provider did not accept your key. Your answer is saved and waits.",
    "ai_provider_quota": "Your account at the provider has no credit left. Your answer is saved and waits.",
    "ai_model_not_found": "The provider does not know this model or deployment. Your answer is saved and waits.",
    "ai_unsupported": "This model refused RecallSpring's grading request. Your answer is saved and waits.",
    "ai_busy": "The provider is busy. Your answer is saved; grade it again later.",
    "ai_unavailable": "The provider could not be reached. Your answer is saved; grade it again later.",
    "ai_timeout": "The provider took too long. Your answer is saved; grade it again later.",
    "ai_invalid_output": "The feedback could not be read. Your answer is saved; grade it again.",
    "ai_declined": "Claude declined to grade this answer. Your answer is saved; grade it again or with another model.",
    "photos_need_assistant": "Answers with photos are graded by your assistant for now.",
    "ai_not_offered": "This server does not offer your model's provider. Your answer is saved; choose another model.",
}


def price_for(model: str | None) -> tuple[float, float] | None:
    name = (model or "").lower()
    best = max((k for k in PRICES if name.startswith(k)), key=len, default=None)
    return PRICES[best] if best else None


def label(provider: str | None) -> str | None:
    return {**openai_compat.LABELS, **anthropic_api.LABELS}.get(provider or "", provider)


def _reason(provider: str | None, last_error: str | None) -> str | None:
    reason = REASONS.get(last_error or "")
    if reason and last_error == "ai_provider_quota" and provider == "anthropic_api":
        reason = "No credit left at the provider. Top up at console.anthropic.com, then test again."
    return reason


def is_claude(provider: str | None) -> bool:
    return provider in anthropic_api.PROVIDERS


def max_output(provider: str | None) -> int:
    s = get_settings()
    return s.grading_claude_max_output_tokens if is_claude(provider) else s.grading_max_output_tokens


# --------------------------------------------------------------------------- money


def _month_start(user: User, now: datetime) -> datetime:
    try:
        tz = ZoneInfo(user.timezone)
    except Exception:  # noqa: BLE001 - an unknown zone falls back to UTC
        tz = ZoneInfo("UTC")
    local = now.astimezone(tz)
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def month_spent(db: Session, user: User) -> Decimal:
    start = _month_start(user, clock.now())
    total = db.scalar(
        select(func.coalesce(func.sum(AiUsageLedger.cost_usd), 0)).where(
            AiUsageLedger.user_id == user.id, AiUsageLedger.created_at >= start
        )
    )
    return Decimal(total or 0)


def cost(row: AiGradingSettings, input_tokens: int, output_tokens: int) -> Decimal:
    return _usd((Decimal(row.price_in_per_mtok), Decimal(row.price_out_per_mtok)), input_tokens, output_tokens)


def _usd(prices: tuple[Decimal, Decimal] | None, input_tokens: int, output_tokens: int) -> Decimal:
    if prices is None:
        return Decimal(0)
    usd = (Decimal(input_tokens) * prices[0] + Decimal(output_tokens) * prices[1]) / Decimal(1_000_000)
    return usd.quantize(Decimal("0.000001"))


def largest_cost(row: AiGradingSettings, request: StructuredRequest) -> Decimal:
    chars = len(request.instructions) + len(request.input_text) + len(json.dumps(request.json_schema))
    return cost(row, math.ceil(chars / CHARS_PER_TOKEN), max_output(row.provider))


def per_answer(db: Session, user: User, row: AiGradingSettings) -> Decimal:
    """What one answer costs: the month's average when there is one, otherwise a typical call at these prices."""
    start = _month_start(user, clock.now())
    avg = db.scalar(
        select(func.avg(AiUsageLedger.cost_usd)).where(
            AiUsageLedger.user_id == user.id,
            AiUsageLedger.created_at >= start,
            AiUsageLedger.task == "evaluation",
            AiUsageLedger.outcome == "ok",
        )
    )
    if avg is not None:
        return Decimal(avg).quantize(Decimal("0.000001"))
    return cost(row, TYPICAL_IN_TOKENS, TYPICAL_OUT_TOKENS)


def per_answer_with(db: Session, user: User, m: AiGradingModel) -> Decimal:
    """What one answer costs with this model: this month's average for the model the provider reported, otherwise a
    typical call at its prices."""
    start = _month_start(user, clock.now())
    avg = None
    if m.reported_model:
        avg = db.scalar(
            select(func.avg(AiUsageLedger.cost_usd)).where(
                AiUsageLedger.user_id == user.id,
                AiUsageLedger.created_at >= start,
                AiUsageLedger.task == "evaluation",
                AiUsageLedger.outcome == "ok",
                AiUsageLedger.model == m.reported_model,
            )
        )
    if avg is not None:
        return Decimal(avg).quantize(Decimal("0.000001"))
    usd = (
        Decimal(TYPICAL_IN_TOKENS) * Decimal(m.price_in_per_mtok)
        + Decimal(TYPICAL_OUT_TOKENS) * Decimal(m.price_out_per_mtok)
    ) / Decimal(1_000_000)
    return usd.quantize(Decimal("0.000001"))


def _reserve(
    db: Session,
    user: User,
    row: AiGradingSettings,
    request: StructuredRequest,
    task: str,
    attempt_id: uuid.UUID | None,
    connection_id: uuid.UUID | None = None,
) -> AiUsageLedger:
    """Write the pending ledger row, or refuse when the call could pass the limit. ``row`` is locked by the caller."""
    largest = largest_cost(row, request)
    if month_spent(db, user) + largest > Decimal(row.monthly_limit_usd):
        raise ApiError(
            409,
            "grading_limit_reached",
            f"Monthly limit reached (${Decimal(row.monthly_limit_usd):.2f}). "
            "Your answer is saved and waits for a grade.",
            {"limit_usd": float(row.monthly_limit_usd)},
        )
    entry = AiUsageLedger(
        user_id=user.id,
        provider=row.provider,
        connection_id=connection_id,
        model=row.model,
        task=task,
        attempt_id=attempt_id,
        cost_usd=largest,
        outcome="pending",
        created_at=clock.now(),
    )
    db.add(entry)
    db.flush()
    return entry


def _settle(
    entry_id: uuid.UUID, row: AiGradingSettings | None, usage: Usage | None, model: str | None, error: str | None
):
    """Replace the reservation with what the provider reported. A refused request (an HTTP error) costs nothing; a
    timeout keeps the reservation, because the provider may have billed it."""
    with new_session() as db:
        entry = db.get(AiUsageLedger, entry_id, with_for_update=True)
        if entry is None:
            return
        if usage is not None and row is not None:
            entry.input_tokens = usage.input_tokens
            entry.output_tokens = usage.output_tokens
            entry.cached_tokens = usage.cache_read_input_tokens
            entry.cost_usd = cost(row, usage.input_tokens, usage.output_tokens)
        elif error not in (None, "ai_timeout", "ai_invalid_output"):
            entry.cost_usd = Decimal(0)
        if model:
            entry.model = model[:120]
        entry.outcome = "failed" if error else "ok"
        entry.error_code = error
        db.commit()


# --------------------------------------------------------------------------- settings and connections


def settings_row(db: Session, user_id: uuid.UUID, lock: bool = False) -> AiGradingSettings | None:
    return db.get(AiGradingSettings, user_id, with_for_update=lock)


def connections_of(db: Session, user_id: uuid.UUID) -> list[AiGradingConnection]:
    return list(
        db.scalars(
            select(AiGradingConnection)
            .where(AiGradingConnection.user_id == user_id)
            .order_by(AiGradingConnection.created_at, AiGradingConnection.id)
        )
    )


def models_of(db: Session, user_id: uuid.UUID, connection_id: uuid.UUID | None = None) -> list[AiGradingModel]:
    q = select(AiGradingModel).where(AiGradingModel.user_id == user_id)
    if connection_id is not None:
        q = q.where(AiGradingModel.connection_id == connection_id)
    return list(db.scalars(q.order_by(AiGradingModel.created_at, AiGradingModel.model)))


def _own_model(db: Session, user_id: uuid.UUID, model_id: uuid.UUID) -> AiGradingModel:
    m = db.get(AiGradingModel, model_id)
    if m is None or m.user_id != user_id:
        raise ApiError(404, "grading_model_not_found", "This model is not in your grading settings.")
    return m


def _own_connection(
    db: Session, user_id: uuid.UUID, connection_id: uuid.UUID, lock: bool = False
) -> AiGradingConnection:
    c = db.get(AiGradingConnection, connection_id, with_for_update=lock)
    if c is None or c.user_id != user_id:
        raise ApiError(404, "grading_connection_not_found", "This connection is not in your grading settings.")
    return c


def default_connection(db: Session, row: AiGradingSettings) -> AiGradingConnection | None:
    m = db.get(AiGradingModel, row.default_model_id) if row.default_model_id else None
    return db.get(AiGradingConnection, m.connection_id) if m is not None else None


def _mirrors(row: AiGradingSettings, conn: AiGradingConnection) -> bool:
    """The settings row names this connection (the default model's): its key is also in ``grading-<user>.age``."""
    return conn.provider == row.provider and conn.base_url == row.base_url


def connection_key(row: AiGradingSettings | None, conn: AiGradingConnection) -> str | None:
    """The connection's key. Before migration 0049 the one key lived in ``grading-<user>.age``; the connection the
    settings row names gets its own file from it the first time it is read."""
    key = keys.load(conn.user_id, conn.id)
    if key is None and row is not None and _mirrors(row, conn):
        key = keys.load(conn.user_id)
        if key is not None:
            keys.save(conn.user_id, key, conn.id)
    return key


def _mirror(db: Session, row: AiGradingSettings, sync_key: bool) -> None:
    """Keep the settings row's single-connection columns equal to the default model and its connection, which the
    previous version reads; with ``sync_key`` also ``grading-<user>.age`` (the default connection's key)."""
    m = db.get(AiGradingModel, row.default_model_id) if row.default_model_id else None
    if m is None:
        return
    c = db.get(AiGradingConnection, m.connection_id)
    assert c is not None
    if sync_key:
        if not _mirrors(row, c):
            old = db.scalar(
                select(AiGradingConnection).where(
                    AiGradingConnection.user_id == row.user_id,
                    AiGradingConnection.provider == row.provider,
                    AiGradingConnection.base_url == row.base_url,
                )
            )
            if old is not None:
                connection_key(row, old)  # it gets its own file before the shared one changes
        key = connection_key(row, c)
        if key is not None:
            keys.save(row.user_id, key)
        else:
            keys.delete(row.user_id)
    row.provider, row.base_url, row.key_hint = c.provider, c.base_url, c.key_hint
    row.state, row.last_error, row.tested_at = c.state, c.last_error, c.tested_at
    row.model, row.reported_model = m.model, m.reported_model
    row.price_in_per_mtok, row.price_out_per_mtok = m.price_in_per_mtok, m.price_out_per_mtok


def pick_model(
    db: Session, row: AiGradingSettings, bloom_level: int, model_id: uuid.UUID | None = None
) -> AiGradingModel | None:
    """The model for this answer: the one asked for (Grade again with…), else the model for harder questions when the
    rule is on and the question is Bloom 4-5, else the default. Never another one when that one fails."""
    m = None
    if model_id is not None:
        m = _own_model(db, row.user_id, model_id)
    elif row.harder_model_id is not None and bloom_level >= HARDER_FROM_LEVEL:
        m = db.get(AiGradingModel, row.harder_model_id)
    if m is None and row.default_model_id is not None:
        m = db.get(AiGradingModel, row.default_model_id)
    return m


def _call_row(row: AiGradingSettings, conn: AiGradingConnection, m: AiGradingModel) -> AiGradingSettings:
    """A detached settings-shaped copy for one call: the connection's address, the model and its prices, the
    learner's limit."""
    return AiGradingSettings(
        user_id=row.user_id,
        provider=conn.provider,
        base_url=conn.base_url,
        model=m.model,
        reported_model=m.reported_model,
        price_in_per_mtok=m.price_in_per_mtok,
        price_out_per_mtok=m.price_out_per_mtok,
        monthly_limit_usd=row.monthly_limit_usd,
        mode=row.mode,
        state=conn.state,
    )


def _model_view(db: Session, user: User, row: AiGradingSettings, m: AiGradingModel, provider: str) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "connection_id": str(m.connection_id),
        "model": m.model,
        "reported_model": m.reported_model,
        "price_in_per_mtok": float(m.price_in_per_mtok),
        "price_out_per_mtok": float(m.price_out_per_mtok),
        "per_answer_usd": float(per_answer_with(db, user, m)),
        "is_default": m.id == row.default_model_id,
        "is_harder": m.id == row.harder_model_id,
        # Claude only: how much it thinks before grading; None elsewhere.
        "effort": (m.effort or anthropic_api.DEFAULT_EFFORT) if is_claude(provider) else None,
    }


def view(db: Session, user: User) -> dict[str, Any]:
    row = settings_row(db, user.id)
    allow_private = _allow_private()
    common = {
        "providers": list(offered_providers()),
        "cloud": get_settings().deployment == "cloud",
        "allow_private_urls": allow_private,
        "max_connections": MAX_CONNECTIONS,
        "max_models": MAX_MODELS,
    }
    if row is None:
        return {"configured": False, **common}
    spent = month_spent(db, user)
    each = per_answer(db, user, row)
    start = _month_start(user, clock.now())
    by_connection = {
        cid: Decimal(total or 0)
        for cid, total in db.execute(
            select(AiUsageLedger.connection_id, func.sum(AiUsageLedger.cost_usd))
            .where(AiUsageLedger.user_id == user.id, AiUsageLedger.created_at >= start)
            .group_by(AiUsageLedger.connection_id)
        )
    }
    default_conn = default_connection(db, row)
    models = models_of(db, user.id)
    connections = []
    for c in connections_of(db, user.id):
        connections.append(
            {
                "id": str(c.id),
                "provider": c.provider,
                "provider_label": label(c.provider),
                "base_url": c.base_url,
                "key_hint": c.key_hint,
                "has_key": connection_key(row, c) is not None,
                "state": c.state,
                "offered": offered(c.provider),
                "last_error": c.last_error,
                "reason": _reason(c.provider, c.last_error) if offered(c.provider) else NOT_OFFERED,
                "tested_at": c.tested_at.isoformat() if c.tested_at else None,
                "month_spent_usd": float(by_connection.get(c.id, Decimal(0))),
                "is_default": default_conn is not None and c.id == default_conn.id,
                "models": [_model_view(db, user, row, m, c.provider) for m in models if m.connection_id == c.id],
            }
        )
    flat = [m for c in connections for m in c["models"]]
    return {
        "configured": True,
        **common,
        # The default model and its connection (what grades an answer unless the harder-question rule applies).
        "provider": row.provider,
        "provider_label": label(row.provider),
        "base_url": row.base_url,
        "model": row.model,
        "reported_model": row.reported_model,
        "price_in_per_mtok": float(row.price_in_per_mtok),
        "price_out_per_mtok": float(row.price_out_per_mtok),
        "key_hint": row.key_hint,
        "has_key": any(c["has_key"] for c in connections if c["is_default"]),
        "state": row.state,
        "last_error": row.last_error,
        "reason": _reason(row.provider, row.last_error),
        "tested_at": row.tested_at.isoformat() if row.tested_at else None,
        # Shared by all connections.
        "monthly_limit_usd": float(row.monthly_limit_usd),
        "mode": row.mode,
        "month_spent_usd": float(spent),
        "earlier_spent_usd": float(by_connection.get(None, Decimal(0))),
        "limit_reached": spent + each > Decimal(row.monthly_limit_usd),
        "near_limit": spent >= Decimal(row.monthly_limit_usd) * Decimal("0.8"),
        "per_answer_usd": float(each),
        "default_model_id": str(row.default_model_id) if row.default_model_id else None,
        "harder_model_id": str(row.harder_model_id) if row.harder_model_id else None,
        "not_working": sum(1 for c in connections if c["state"] != "working"),
        # The default model is on a connection this server does not offer: answers wait (never another key).
        "default_not_offered": default_conn is not None and not offered(default_conn.provider),
        "connections": connections,
        "models": flat,
    }


def _provider(row: AiGradingSettings, api_key: str, effort: str | None = None) -> Any:
    """The adapter for one connection: Claude through Anthropic's SDK, everything else through the OpenAI-compatible
    one. Never another provider than the row names."""
    s = get_settings()
    if is_claude(row.provider):
        return anthropic_api.AnthropicProvider(
            row.provider,
            row.base_url,
            row.model,
            api_key,
            timeout=s.grading_claude_timeout_seconds,
            max_output=max_output(row.provider),
            effort=effort,
        )
    return openai_compat.OpenAICompatibleProvider(
        row.provider,
        row.base_url,
        row.model,
        api_key,
        timeout=s.grading_timeout_seconds,
        max_output=s.grading_max_output_tokens,
        allow_private=_allow_private(),
    )


def _normalize_url(provider: str, raw: str | None) -> str:
    try:
        if is_claude(provider):
            return anthropic_api.normalize_url(provider, raw)
        return openai_compat.normalize_url(provider, raw or "", _allow_private())
    except (openai_compat.UrlRefused, anthropic_api.UrlRefused) as exc:
        raise ApiError(422, "grading_url_refused", str(exc)) from exc


TEST_QUESTION = "Name the process by which plants turn light into chemical energy."
TEST_ANSWER = "Photosynthesis."


def _same_address(
    db: Session, user_id: uuid.UUID, provider: str, base_url: str, other_than: uuid.UUID | None
) -> AiGradingConnection | None:
    q = select(AiGradingConnection).where(
        AiGradingConnection.user_id == user_id,
        AiGradingConnection.provider == provider,
        AiGradingConnection.base_url == base_url,
    )
    if other_than is not None:
        q = q.where(AiGradingConnection.id != other_than)
    return db.scalar(q)


def _check_room(db: Session, user_id: uuid.UUID, new_connection: bool) -> None:
    if new_connection and len(connections_of(db, user_id)) >= MAX_CONNECTIONS:
        raise ApiError(409, "grading_too_many_connections", f"At most {MAX_CONNECTIONS} connections.")
    if len(models_of(db, user_id)) >= MAX_MODELS:
        raise ApiError(409, "grading_too_many_models", f"At most {MAX_MODELS} models in all.")


EXISTS = "You already have this connection. Add the model there."


async def test_and_save(
    user_id: uuid.UUID, values: dict[str, Any], api_key: str | None, request_id: str
) -> dict[str, Any]:
    """Set up grading (the first connection, with the monthly limit), or change a connection's address, key or model
    (``connection_id``; without it, the default model's connection). Tested with one tiny grading request first; the
    key is kept only if it worked."""
    return await _save_connection(user_id, values, api_key, request_id, add=False)


async def add_connection(
    user_id: uuid.UUID, values: dict[str, Any], api_key: str | None, request_id: str
) -> dict[str, Any]:
    """Another connection with its first model (2026-11-29), tested first. It shares the limit and does not become
    the default."""
    return await _save_connection(user_id, values, api_key, request_id, add=True)


async def _save_connection(
    user_id: uuid.UUID, values: dict[str, Any], api_key: str | None, request_id: str, add: bool
) -> dict[str, Any]:
    """Prices: the ones given, else the list price of the model the provider reported; neither → 422."""
    provider = values["provider"]
    if provider not in PROVIDERS:
        raise ApiError(422, "unknown_provider", "Choose one of the providers in the list.")
    base_url = _normalize_url(provider, values.get("base_url"))
    if provider == "openai_compatible" and urlsplit(base_url).hostname == openai_compat.OPENAI_HOST:
        provider, base_url = "openai", openai_compat.OPENAI_URL  # OpenAI itself is its own choice (2026-12-07)
    _check_offered(provider)
    model = (values.get("model") or "").strip()
    if not model or len(model) > 120:
        raise ApiError(422, "grading_model_missing", "Enter the deployment name (Azure) or the model.")
    if api_key is not None and (len(api_key.strip()) > keys.MAX_KEY_CHARS or not api_key.strip()):
        raise ApiError(422, "grading_key_invalid", "Paste the key exactly as the provider shows it.")
    wanted: uuid.UUID | None = values.get("connection_id")

    def current() -> tuple[dict[str, Any], str | None]:
        with new_session() as db:
            row = settings_row(db, user_id)
            if add and row is None:
                raise ApiError(409, "grading_not_set_up", "Set up grading in the app first.")
            target = None
            if wanted is not None and not add:  # a named connection is the learner's own, set up or not
                target = _own_connection(db, user_id, wanted)
            elif row is not None and not add:
                target = default_connection(db, row)
            if add:
                _check_room(db, user_id, new_connection=True)
            if _same_address(db, user_id, provider, base_url, target.id if target else None) is not None:
                raise ApiError(409, "grading_connection_exists", EXISTS)
            snap = {
                "mode": row.mode if row else None,
                "limit": row.monthly_limit_usd if row else None,
                "target": target.id if target else None,
                "address": (target.provider, target.base_url) if target else None,
            }
            return snap, (connection_key(row, target) if target else None)

    snap, saved_key = await run_in_threadpool(current)
    limit = values.get("monthly_limit_usd")
    if limit is None and snap["limit"] is None:
        raise ApiError(422, "grading_limit_missing", "Set a monthly limit.")
    # A saved key goes only where it went before: a new provider or address needs the key pasted again.
    if api_key is None and saved_key is not None and snap["address"] != (provider, base_url):
        raise ApiError(422, "grading_key_missing", "Paste the key for this address.")
    key = api_key.strip() if api_key else saved_key
    if key is None and (provider in ("azure_openai", "openai") or is_claude(provider)):
        raise ApiError(422, "grading_key_missing", "Paste your key.")

    test = AiGradingSettings(
        user_id=user_id,
        provider=provider,
        base_url=base_url,
        model=model,
        price_in_per_mtok=Decimal(str(values.get("price_in_per_mtok") or 0)),
        price_out_per_mtok=Decimal(str(values.get("price_out_per_mtok") or 0)),
        monthly_limit_usd=Decimal(str(limit if limit is not None else snap["limit"])).quantize(CENT),
        mode=values.get("mode") or snap["mode"] or "when_asked",  # sending on every save is the learner's own choice
        state="working",
    )
    started = clock.now()
    result = await _try(test, key or "", values, user_id, request_id, snap["target"])
    reported = result.model

    def store() -> dict[str, Any]:
        with new_session() as db:
            user = db.get(User, user_id)
            assert user is not None
            row = settings_row(db, user_id, lock=True)
            first = row is None
            before = None if row is None else _audit_values(row)
            if row is None:
                if add:
                    raise ApiError(409, "grading_not_set_up", "Set up grading in the app first.")
                row = AiGradingSettings(
                    user_id=user_id,
                    provider=provider,
                    base_url=base_url,
                    model=model,
                    price_in_per_mtok=test.price_in_per_mtok,
                    price_out_per_mtok=test.price_out_per_mtok,
                    monthly_limit_usd=test.monthly_limit_usd,
                    mode=test.mode,
                    state="working",
                )
                db.add(row)
                db.flush()
            conn = None
            if snap["target"] is not None:
                conn = db.get(AiGradingConnection, snap["target"], with_for_update=True)
                if conn is None:
                    raise ApiError(409, "grading_connection_not_found", "This connection was removed meanwhile.")
            if _same_address(db, user_id, provider, base_url, conn.id if conn else None) is not None:
                raise ApiError(409, "grading_connection_exists", EXISTS)
            new = conn is None
            if conn is None:
                if not first:
                    _check_room(db, user_id, new_connection=True)
                conn = AiGradingConnection(
                    user_id=user_id, provider=provider, base_url=base_url, state="working", created_at=clock.now()
                )
                db.add(conn)
                db.flush()
            holds_default = (d := default_connection(db, row)) is not None and d.id == conn.id
            moved = not new and (conn.provider, conn.base_url) != (provider, base_url)
            if moved:  # the other models were deployments at the old address
                gone = models_of(db, user_id, conn.id)
                for m in gone:
                    if row.default_model_id == m.id:
                        row.default_model_id = None
                    if row.harder_model_id == m.id:
                        row.harder_model_id = None
                db.flush()
                for m in gone:
                    db.delete(m)
                db.flush()
            conn.provider, conn.base_url = provider, base_url
            conn.state, conn.last_error, conn.tested_at = "working", None, clock.now()
            if api_key:
                keys.save(user_id, key or "", conn.id)
                conn.key_hint = keys.hint(key or "")
            elif moved:
                keys.delete(user_id, conn.id)
                conn.key_hint = None
            chosen = _upsert_model(db, user_id, conn, test, reported)
            # Changing the default's connection makes the tested model the default, as with one connection.
            if first or holds_default or row.default_model_id is None:
                row.default_model_id = chosen.id
            if row.harder_model_id == row.default_model_id:
                row.harder_model_id = None
            if limit is not None:
                row.monthly_limit_usd = test.monthly_limit_usd
            if values.get("mode"):
                row.mode = values["mode"]
            db.flush()
            _mirror(db, row, sync_key=True)
            db.flush()
            _ledger_test(db, user_id, test, result, conn.id)
            if first:
                action = "ai.grading_key_added"
            elif new:
                action = "ai.grading_connection_added"
            else:
                action = "ai.grading_key_added" if api_key else "ai.grading_settings_changed"
            audit(
                db,
                actor_id=user_id,
                action=action,
                details={
                    "before": before,
                    "after": _audit_values(row),
                    "connection": _audit_connection(conn),
                    "reported_model": reported,
                    "test_ms": int((clock.now() - started).total_seconds() * 1000),
                },
                request_id=request_id,
            )
            db.commit()
            return view(db, user)

    return await run_in_threadpool(store)


async def _try(
    row: AiGradingSettings,
    key: str,
    values: dict[str, Any],
    user_id: uuid.UUID,
    request_id: str,
    connection_id: uuid.UUID | None = None,
) -> Any:
    """One tiny grading request with this connection and model. Sets the row's prices: the ones given, else the list
    price of the model the provider reported; neither → 422 ``grading_price_missing`` (the test itself worked)."""
    request = _strict(
        build_evaluation_request(
            model=row.model,
            question_prompt=TEST_QUESTION,
            bloom_level=1,
            expected_points=["Photosynthesis"],
            answer_text=TEST_ANSWER,
            answer_mode="closed_notes",
            sources=[],
        )
    )
    try:
        result = await _provider(row, key, values.get("effort")).generate_structured(request)
    except ProviderError as exc:
        usage = getattr(exc, "usage", None)
        await run_in_threadpool(_audit_test, user_id, row.provider, row.model, exc.code, request_id, usage)
        if usage is not None:  # a reply came back and was billed, even though the test failed
            billed_as = getattr(exc, "model", "") or row.model
            prices = _given_or_list(values, billed_as, row.model)
            await run_in_threadpool(
                _ledger_unsaved_test, user_id, row.provider, billed_as, usage, prices, exc.code, connection_id
            )
        message = REASONS.get(exc.code, "The test request failed.").split(". Your answer")[0] + "."
        raise ApiError(422, "grading_test_failed", f"Test failed: {message}", {"reason": exc.code}) from exc
    reported = result.model
    prices = _given_or_list(values, reported, row.model)
    if prices is None:
        if result.usage is not None:
            billed_as = reported or row.model
            await run_in_threadpool(
                _ledger_unsaved_test,
                user_id,
                row.provider,
                billed_as,
                result.usage,
                None,
                "price_missing",
                connection_id,
            )
        raise ApiError(
            422,
            "grading_price_missing",
            f"The test worked ({reported}). Enter its price per million tokens from your provider's price page.",
            {"reported_model": reported},
        )
    row.price_in_per_mtok, row.price_out_per_mtok = prices
    return result


def _given_or_list(values: dict[str, Any], reported: str | None, model: str) -> tuple[Decimal, Decimal] | None:
    """The prices the learner gave, else the list price of the reported (or named) model, else None."""
    if values.get("price_in_per_mtok") is not None and values.get("price_out_per_mtok") is not None:
        return Decimal(str(values["price_in_per_mtok"])), Decimal(str(values["price_out_per_mtok"]))
    known = price_for(reported) or price_for(model)
    return (Decimal(str(known[0])), Decimal(str(known[1]))) if known else None


def _ledger_unsaved_test(
    user_id: uuid.UUID,
    provider: str,
    model: str,
    usage: Usage,
    prices: tuple[Decimal, Decimal] | None,
    error_code: str,
    connection_id: uuid.UUID | None = None,
) -> None:
    """A test the provider billed although nothing was saved (2026-11-29): its tokens count towards the monthly
    limit like every other call. Without a price it costs 0 until the learner enters one (``_ledger_test``)."""
    with new_session() as db:
        if connection_id is not None and db.get(AiGradingConnection, connection_id) is None:
            connection_id = None
        db.add(
            AiUsageLedger(
                user_id=user_id,
                provider=provider,
                connection_id=connection_id,
                model=model[:120],
                task="test",
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cached_tokens=usage.cache_read_input_tokens,
                cost_usd=_usd(prices, usage.input_tokens, usage.output_tokens),
                outcome="failed",
                error_code=error_code,
                created_at=clock.now(),
            )
        )
        db.commit()


def _ledger_test(
    db: Session, user_id: uuid.UUID, row: AiGradingSettings, result: Any, connection_id: uuid.UUID | None = None
) -> None:
    usage = result.usage
    billed_as = (result.model or row.model)[:120]
    db.add(
        AiUsageLedger(
            user_id=user_id,
            provider=row.provider,
            connection_id=connection_id,
            model=billed_as,
            task="test",
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
            cached_tokens=usage.cache_read_input_tokens if usage else 0,
            cost_usd=cost(row, usage.input_tokens, usage.output_tokens) if usage else Decimal(0),
            outcome="ok",
            created_at=clock.now(),
        )
    )
    # Earlier tests of this model that had no price yet: priced now, in the month they were made.
    unpriced = select(AiUsageLedger).where(
        AiUsageLedger.user_id == user_id,
        AiUsageLedger.task == "test",
        AiUsageLedger.error_code == "price_missing",
        AiUsageLedger.cost_usd == 0,
        AiUsageLedger.model.in_({billed_as, row.model[:120]}),
    )
    for entry in db.scalars(unpriced.with_for_update()):
        entry.cost_usd = cost(row, entry.input_tokens, entry.output_tokens)
        if entry.connection_id is None:
            entry.connection_id = connection_id


def _upsert_model(
    db: Session, user_id: uuid.UUID, conn: AiGradingConnection, row: AiGradingSettings, reported: str | None
) -> AiGradingModel:
    """The model ``row`` names in this connection, created or updated with the prices and reported model from its
    test."""
    m = db.scalar(
        select(AiGradingModel).where(AiGradingModel.connection_id == conn.id, AiGradingModel.model == row.model)
    )
    if m is None:
        m = AiGradingModel(user_id=user_id, connection_id=conn.id, model=row.model, created_at=clock.now())
        db.add(m)
    m.price_in_per_mtok, m.price_out_per_mtok = row.price_in_per_mtok, row.price_out_per_mtok
    m.reported_model, m.tested_at = reported, clock.now()
    db.flush()
    return m


def _audit_values(row: AiGradingSettings) -> dict[str, Any]:
    return {
        "provider": row.provider,
        "base_url": row.base_url,
        "model": row.model,
        "price_in_per_mtok": float(row.price_in_per_mtok),
        "price_out_per_mtok": float(row.price_out_per_mtok),
        "monthly_limit_usd": float(row.monthly_limit_usd),
        "mode": row.mode,
        "default_model_id": str(row.default_model_id) if row.default_model_id else None,
        "harder_model_id": str(row.harder_model_id) if row.harder_model_id else None,
    }


def _audit_connection(c: AiGradingConnection) -> dict[str, Any]:
    return {"id": str(c.id), "provider": c.provider, "base_url": c.base_url, "key_hint": c.key_hint}


def _audit_test(
    user_id: uuid.UUID, provider: str, model: str, code: str, request_id: str, usage: Usage | None = None
) -> None:
    with new_session() as db:
        audit(
            db,
            actor_id=user_id,
            action="ai.grading_test_failed",
            details={"provider": provider, "model": model, "reason": code, "billed": usage is not None},
            request_id=request_id,
        )
        db.commit()


def change_options(
    db: Session,
    ctx: WriteCtx,
    mode: str | None,
    limit: float | None,
    harder: uuid.UUID | None = None,
    set_harder: bool = False,
) -> AiGradingSettings:
    """``set_harder``: change the rule for harder questions; ``harder`` None turns it off. Any model of any
    connection."""
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    before = _audit_values(row)
    if mode is not None:
        row.mode = mode
    if limit is not None:
        row.monthly_limit_usd = Decimal(str(limit)).quantize(CENT)
    if set_harder:
        if harder is not None:
            chosen = _own_model(db, ctx.user.id, harder)
            _check_offered(getattr(db.get(AiGradingConnection, chosen.connection_id), "provider", None))
            if harder == row.default_model_id:
                raise ApiError(422, "grading_harder_is_default", "Choose a model other than the default one.")
        row.harder_model_id = harder
    audit(
        db,
        actor_id=ctx.user.id,
        action="ai.grading_settings_changed",
        details={"before": before, "after": _audit_values(row)},
        request_id=ctx.request_id,
    )
    db.flush()
    return row


def remove(db: Session, ctx: WriteCtx) -> None:
    """Remove all keys: deletes every key file, the connections, their models and the settings; grades already
    given and the ledger stay."""
    row = settings_row(db, ctx.user.id, lock=True)
    keys.delete_all(ctx.user.id)
    conns = connections_of(db, ctx.user.id)
    if row is not None:
        audit(
            db,
            actor_id=ctx.user.id,
            action="ai.grading_key_removed",
            details={
                "provider": row.provider,
                "model": row.model,
                "key_hint": row.key_hint,
                "connections": [_audit_connection(c) for c in conns],
            },
            request_id=ctx.request_id,
        )
        db.delete(row)
        db.flush()
    for m in models_of(db, ctx.user.id):
        db.delete(m)
    db.flush()
    for c in conns:
        db.delete(c)
    db.flush()


def remove_connection(db: Session, ctx: WriteCtx, connection_id: uuid.UUID) -> None:
    """Remove one connection: its key file and its models. Grades it gave stay. The default model's connection can
    only go when it is the last one (that is Remove all keys)."""
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    conn = _own_connection(db, ctx.user.id, connection_id, lock=True)
    default = default_connection(db, row)
    if default is not None and default.id == conn.id:
        if len(connections_of(db, ctx.user.id)) > 1:
            raise ApiError(
                409, "grading_connection_has_default", "Choose a default model from another connection first."
            )
        remove(db, ctx)
        return
    gone = models_of(db, ctx.user.id, conn.id)
    if row.harder_model_id in {m.id for m in gone}:
        row.harder_model_id = None
        db.flush()
    audit(
        db,
        actor_id=ctx.user.id,
        action="ai.grading_connection_removed",
        details={**_audit_connection(conn), "models": [m.model for m in gone]},
        request_id=ctx.request_id,
    )
    for m in gone:
        db.delete(m)
    db.flush()
    db.delete(conn)
    db.flush()
    keys.delete(ctx.user.id, conn.id)


async def add_model(user_id: uuid.UUID, values: dict[str, Any], request_id: str) -> dict[str, Any]:
    """Another model through one of the learner's connections (``connection_id``; without it, the default model's)
    and its key, tested first (2026-11-29)."""
    name = (values.get("model") or "").strip()
    if not name or len(name) > 120:
        raise ApiError(422, "grading_model_missing", "Enter the deployment name (Azure) or the model.")
    wanted: uuid.UUID | None = values.get("connection_id")

    def current() -> tuple[AiGradingSettings, uuid.UUID, str | None] | None:
        with new_session() as db:
            row = settings_row(db, user_id)
            if row is None:
                return None
            conn = _own_connection(db, user_id, wanted) if wanted else default_connection(db, row)
            if conn is None:
                return None
            _check_offered(conn.provider)
            if any(m.model == name for m in models_of(db, user_id, conn.id)):
                raise ApiError(409, "grading_model_exists", "This model is already in your list.")
            _check_room(db, user_id, new_connection=False)
            first = models_of(db, user_id, conn.id)[0]
            return _call_row(row, conn, first), conn.id, connection_key(row, conn)

    found = await run_in_threadpool(current)
    if found is None or found[2] is None:
        raise ApiError(409, "grading_not_set_up", "Add your key in Settings › Assistants first.")
    call, connection_id, key = found
    call.model = name
    result = await _try(call, key or "", values, user_id, request_id, connection_id)

    def store() -> dict[str, Any]:
        with new_session() as db:
            user = db.get(User, user_id)
            assert user is not None
            settings_row(db, user_id, lock=True)
            conn = db.get(AiGradingConnection, connection_id)
            if conn is None:
                raise ApiError(409, "grading_connection_not_found", "This connection was removed meanwhile.")
            m = _upsert_model(db, user_id, conn, call, result.model)
            _ledger_test(db, user_id, call, result, conn.id)
            audit(
                db,
                actor_id=user_id,
                action="ai.grading_model_added",
                details={
                    "model": m.model,
                    "reported_model": m.reported_model,
                    "connection_id": str(conn.id),
                    **_prices(m),
                },
                request_id=request_id,
            )
            db.commit()
            return view(db, user)

    return await run_in_threadpool(store)


def _prices(m: AiGradingModel) -> dict[str, Any]:
    return {
        "price_in_per_mtok": float(m.price_in_per_mtok),
        "price_out_per_mtok": float(m.price_out_per_mtok),
        "effort": m.effort,
    }


def change_model(
    db: Session,
    ctx: WriteCtx,
    model_id: uuid.UUID,
    price_in: float | None,
    price_out: float | None,
    make_default: bool,
    effort: str | None = None,
) -> None:
    """A model's prices or thinking (Claude), or make it the default, from any connection (no test: the model was
    tested when it was added)."""
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    m = _own_model(db, ctx.user.id, model_id)
    conn = db.get(AiGradingConnection, m.connection_id)
    assert conn is not None
    before = {**_prices(m), "default": m.id == row.default_model_id}
    if price_in is not None:
        m.price_in_per_mtok = Decimal(str(price_in))
    if price_out is not None:
        m.price_out_per_mtok = Decimal(str(price_out))
    if effort is not None:
        if not is_claude(conn.provider) or effort not in anthropic_api.EFFORTS:
            raise ApiError(422, "grading_effort_unsupported", "Thinking can be chosen for Claude models only.")
        m.effort = effort
    if make_default:
        _check_offered(conn.provider)
    if make_default and row.harder_model_id == m.id:
        row.harder_model_id = None
    if make_default:
        row.default_model_id = m.id
    db.flush()
    _mirror(db, row, sync_key=make_default)  # also keeps the mirrored prices of the default in step
    audit(
        db,
        actor_id=ctx.user.id,
        action="ai.grading_model_changed",
        details={"model": m.model, "before": before, "after": {**_prices(m), "default": m.id == row.default_model_id}},
        request_id=ctx.request_id,
    )
    db.flush()


def remove_model(db: Session, ctx: WriteCtx, model_id: uuid.UUID) -> None:
    """Remove a model that is not the default and not its connection's only one. Grades given with it stay."""
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    m = _own_model(db, ctx.user.id, model_id)
    if m.id == row.default_model_id:
        raise ApiError(409, "grading_model_is_default", "Make another model the default first.")
    if len(models_of(db, ctx.user.id, m.connection_id)) <= 1:
        raise ApiError(409, "grading_last_model", "This is the connection's only model: remove the connection instead.")
    if row.harder_model_id == m.id:
        row.harder_model_id = None
        db.flush()
    audit(
        db,
        actor_id=ctx.user.id,
        action="ai.grading_model_removed",
        details={"model": m.model, "reported_model": m.reported_model, "connection_id": str(m.connection_id)},
        request_id=ctx.request_id,
    )
    db.delete(m)
    db.flush()


# --------------------------------------------------------------------------- grading


def _strict(request: StructuredRequest) -> StructuredRequest:
    """The same request with a schema strict mode accepts; RecallSpring fills in the rubric version itself."""
    from dataclasses import replace

    return replace(
        request,
        json_schema=openai_compat.strict_schema(assessment_output_schema(), drop=("rubric_version", "rubric_scores")),
    )


def in_app(attempt: Attempt) -> bool:
    """Graded with the learner's key: a written answer typed in RecallSpring's own pages, without photos."""
    return attempt.kind == "answer" and attempt.captured_via == "app_ui" and not attempt.photo_ids


async def evaluate(
    user_id: uuid.UUID,
    attempt_id: uuid.UUID,
    request_id: str,
    ctx: WriteCtx | None,
    model_id: uuid.UUID | None = None,
) -> JSONResponse:
    """Grade one saved answer, safe to retry; never two grades. Phase 1 claims the answer (and reserves the cost) in
    its own transaction, phase 2 calls the provider outside any transaction, phase 3 validates and appends the
    assessment (or releases the claim). The learner's own key is used when set up (the key of the chosen model's
    connection); otherwise the server's development provider (mock), if any. ``ctx`` is None for grading on save (no
    idempotency record).

    ``model_id`` (Grade again with…, 2026-11-29): another grade with that model, of any of the learner's connections,
    also for a graded answer; the new grade supersedes the earlier one, which stays visible."""
    settings = get_settings()
    again = model_id is not None

    def claim() -> tuple[JSONResponse | None, dict[str, Any] | None]:
        with new_session() as db:
            if ctx is not None and (replay := replay_if_seen(db, ctx, None)):
                return replay, None
            user = db.get(User, user_id)
            assert user is not None
            row = settings_row(db, user_id, lock=True)
            attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
            question = db.get(Question, attempt.question_id)
            assert question is not None
            call: AiGradingSettings | None = None
            connection_id: uuid.UUID | None = None
            effort: str | None = None
            key: str | None = None
            if row is not None:
                m = pick_model(db, row, question.bloom_level, model_id)
                conn = db.get(AiGradingConnection, m.connection_id) if m is not None else None
                key = connection_key(row, conn) if conn is not None else None
                if conn is not None and not offered(conn.provider):  # never another key instead (ADR-016 §8)
                    attempt.last_evaluation_error = "ai_not_offered"
                    db.commit()
                    raise ApiError(409, "ai_not_offered", REASONS["ai_not_offered"], {"reason": "ai_not_offered"})
                if m is not None and conn is not None and key is not None:
                    call, connection_id, effort = _call_row(row, conn, m), conn.id, m.effort
            if again and call is None:
                raise ApiError(409, "grading_not_set_up", "Add your key in Settings › Assistants first.")
            if call is None and settings.ai_evaluation_provider != "mock":
                raise ApiError(
                    409,
                    "ai_not_configured",
                    "No in-app AI provider is configured for evaluation.",
                    {"reason": "ai_not_configured"},
                )
            if call is not None and attempt.photo_ids:
                raise ApiError(409, "photos_need_assistant", REASONS["photos_need_assistant"])
            if again and not in_app(attempt):
                raise ApiError(
                    409, "not_graded_with_key", "Only answers typed in RecallSpring are graded with your key."
                )
            was_graded = attempt.status == "evaluated"
            if was_graded and not again:  # idempotent, no second grade
                return JSONResponse(attempt_svc.attempt_view(db, attempt)), None
            provider: LLMProvider
            if call is not None:
                provider, model = _provider(call, key or "", effort), call.model
            else:
                provider, model = MockProvider(settings.mock_ai_behavior), "mock-deterministic-v1"
            excerpts = [
                SourceExcerpt(str(s.id), s.citation_label, s.text)
                for s in sections_in_course(db, user_id, question.course_id, parse_refs(question.source_refs))
            ]
            request = build_evaluation_request(
                model=model,
                question_prompt=question.prompt,
                bloom_level=question.bloom_level,
                expected_points=list(question.rubric.get("expected_points", [])),
                answer_text=attempt.answer_text,
                answer_mode=attempt.answer_mode,
                sources=excerpts,
            )
            earlier = effective_assessment(attempt_svc.assessments_for(db, attempt.id)) if was_graded else None
            entry_id = None
            if call is not None:
                request = _strict(request)
                try:
                    entry_id = _reserve(db, user, call, request, "evaluation", attempt.id, connection_id).id
                except ApiError as exc:
                    db.rollback()
                    attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
                    attempt.last_evaluation_error = exc.code
                    db.commit()
                    raise
            claimed_at = attempt_svc.claim_evaluation(db, attempt, settings.ai_evaluation_lease_seconds, again=again)
            if claimed_at is None:
                db.rollback()
                return JSONResponse(attempt_svc.attempt_view(db, attempt)), None
            db.commit()
            return None, {
                "provider": provider,
                "claimed_at": claimed_at,
                "request": request,
                "allowed_refs": [e.section_id for e in excerpts],
                "entry_id": entry_id,
                "row": call,
                "connection_id": connection_id,
                "was_graded": was_graded,
                "supersedes": earlier.id if earlier else None,
            }

    early, job = await run_in_threadpool(claim)
    if early is not None:
        return early
    assert job is not None

    own_key = job["row"] is not None
    failure: str | None = None
    result = None
    billed: Usage | None = None  # usage of a reply that came back but could not be used
    billed_model: str | None = None
    data: dict[str, Any] = {}
    flags: list[str] = []
    for attempt_no in range(len(RETRY_DELAYS) + 1 if own_key else 1):
        failure = None
        try:
            result = await asyncio.wait_for(
                job["provider"].generate_structured(job["request"]), settings.ai_timeout_seconds
            )
            raw = result.data
            if own_key and isinstance(raw, dict):
                raw = {**raw, "rubric_version": RUBRIC_VERSION}
            data, flags = validate_assessment(raw, attempt_id, job["allowed_refs"])
            break
        except TimeoutError:
            failure = "ai_timeout"
            break
        except ProviderError as exc:
            failure = exc.code
            if result is not None:  # the reply arrived but failed validation: it was billed
                billed, billed_model = result.usage, result.model
                result = None
            else:
                billed, billed_model = getattr(exc, "usage", None), getattr(exc, "model", None)
            retry = isinstance(exc, (ProviderBusy, ProviderUnavailable)) and attempt_no < len(RETRY_DELAYS)
            if retry:
                await asyncio.sleep(RETRY_DELAYS[attempt_no])
                continue
            break

    if job["entry_id"] is not None:
        usage = result.usage if result is not None and failure is None else billed
        model = result.model if result is not None and failure is None else billed_model
        await run_in_threadpool(_settle, job["entry_id"], job["row"], usage, model, failure)

    def finish() -> JSONResponse:
        with new_session() as db:
            # The settings row first, as in claim(), so two calls never wait on each other's locks.
            row = settings_row(db, user_id, lock=True) if own_key else None
            conn = (
                db.get(AiGradingConnection, job["connection_id"], with_for_update=True)
                if row is not None and job["connection_id"] is not None
                else None
            )
            attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
            if row is not None and conn is not None:
                if failure in NOT_WORKING:
                    conn.state, conn.last_error = "not_working", failure
                elif failure is None:
                    conn.state, conn.last_error = "working", None
                db.flush()
                _mirror(db, row, sync_key=False)
            if failure is not None:
                back_to = "evaluated" if job["was_graded"] else "saved_awaiting_evaluation"
                attempt_svc.release_failed_claim(db, attempt, job["claimed_at"], failure, request_id, back_to)
                db.commit()
                details = {
                    "attempt_id": str(attempt_id),
                    "status": attempt.status,
                    "reason": failure,
                    "retryable": True,
                }
                if job["connection_id"] is not None:
                    details["connection_id"] = str(job["connection_id"])
                raise ApiError(
                    503,
                    "evaluation_unavailable",
                    REASONS.get(failure, "Answer saved. Feedback is unavailable right now; you can retry later."),
                    details,
                )
            if not attempt_svc.holds_claim(attempt, job["claimed_at"]):
                raise ApiError(409, "evaluation_superseded", "This evaluation was superseded by a newer one.")
            assert result is not None
            user = db.get(User, user_id)
            assert user is not None
            assessment: Assessment = attempt_svc.add_assessment(
                db,
                user_id=user_id,
                attempt=attempt,
                data=data,
                evaluator_kind="ai",
                provider=result.provider,
                model=result.model,
                model_reported_by="provider",
                simulated=result.simulated,
                flags=flags,
                supersedes_id=job["supersedes"],
            )
            attempt.status = "evaluated"
            attempt.last_evaluation_error = None
            db.flush()
            learning_event(
                db,
                user_id=user_id,
                entity_type="assessment",
                entity_id=assessment.id,
                event_type="assessment.recorded",
                payload={
                    "attempt_id": str(attempt_id),
                    "status": assessment.status,
                    "grade": assessment.grade,
                    "provider": assessment.provider,
                    "model": assessment.model,
                    "simulated": assessment.simulated,
                    "prompt_version": EVALUATION_PROMPT_VERSION,
                    "flags": flags,
                    "on_save": ctx is None,
                    "again": again,
                },
                request_id=request_id,
            )
            recompute(db, user, concept_ids_for_question(db, attempt.question_id), clock.now())
            if ctx is not None:
                return commit_with_response(db, ctx, None, 200, attempt_svc.attempt_view(db, attempt))
            db.commit()
            return JSONResponse(attempt_svc.attempt_view(db, attempt))

    return await run_in_threadpool(finish)


def any_key(db: Session, user_id: uuid.UUID) -> bool:
    """Some connection has a key it can be called with."""
    row = settings_row(db, user_id)
    return row is not None and any(connection_key(row, c) is not None for c in connections_of(db, user_id))


async def grade_in_turn(user_id: uuid.UUID, attempt_ids: list[uuid.UUID], request_id: str, on_save: bool) -> None:
    """Grade several saved answers one after another (after the response was sent). ``on_save``: only when the
    learner chose "right away". A failure stays on the answer (it waits, with its reason). The limit stops the rest;
    a rejected key or no credit stops the rest of that connection, an unknown model the rest of that model."""

    def eligible() -> list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]]:
        with new_session() as db:
            row = settings_row(db, user_id)
            if row is None or (on_save and row.mode != "right_away"):
                return []
            attempts = {
                a.id: a
                for a in db.scalars(select(Attempt).where(Attempt.id.in_(attempt_ids), Attempt.user_id == user_id))
            }
            readable: dict[uuid.UUID, bool] = {}
            plan = []
            for attempt_id in attempt_ids:
                a = attempts.get(attempt_id)
                if a is None or not in_app(a) or a.status != "saved_awaiting_evaluation":
                    continue
                question = db.get(Question, a.question_id)
                m = pick_model(db, row, question.bloom_level) if question is not None else None
                if m is None:
                    continue
                if m.connection_id not in readable:
                    conn = db.get(AiGradingConnection, m.connection_id)
                    readable[m.connection_id] = conn is not None and connection_key(row, conn) is not None
                if readable[m.connection_id]:
                    plan.append((attempt_id, m.connection_id, m.id))
            return plan

    plan = await run_in_threadpool(eligible)
    stopped: dict[uuid.UUID, str] = {}  # a connection or a model → the reason its other answers wait
    waiting: dict[str, list[uuid.UUID]] = {}
    for i, (attempt_id, connection_id, model_id) in enumerate(plan):
        reason_before = stopped.get(connection_id) or stopped.get(model_id)
        if reason_before:
            waiting.setdefault(reason_before, []).append(attempt_id)
            continue
        try:
            await evaluate(user_id, attempt_id, request_id, None)
        except ApiError as exc:
            reason = (exc.details or {}).get("reason") if exc.code == "evaluation_unavailable" else exc.code
            if reason in GLOBAL_STOPS:
                # The rest are not sent; each keeps the reason, so the page stops waiting for them.
                waiting.setdefault(str(reason), []).extend(a for a, _, _ in plan[i + 1 :])
                break
            if reason in CONNECTION_STOPS:
                stopped[connection_id] = str(reason)
            elif reason in MODEL_STOPS:
                stopped[model_id] = str(reason)
        except Exception:  # noqa: BLE001 - the answer stays saved and waiting; never lose the rest of the queue
            log.exception("grading on save failed")
    for reason, ids in waiting.items():
        await run_in_threadpool(_mark_waiting, user_id, ids, reason)


# A failure that would happen again for every answer: the rest of a batch is not sent (2026-11-29: the limit and a
# missing provider for all answers; a rejected key or no credit for that connection's; an unknown or refusing model
# for that model's).
GLOBAL_STOPS = ("grading_limit_reached", "ai_not_configured")
CONNECTION_STOPS = ("ai_key_rejected", "ai_provider_quota")
MODEL_STOPS = ("ai_model_not_found", "ai_unsupported")
STOPS_THE_REST = GLOBAL_STOPS + CONNECTION_STOPS + MODEL_STOPS
# These leave the connection "not working" until a call through it succeeds or it is tested again.
NOT_WORKING = CONNECTION_STOPS + MODEL_STOPS


def _mark_waiting(user_id: uuid.UUID, attempt_ids: list[uuid.UUID], reason: str) -> None:
    if not attempt_ids:
        return
    with new_session() as db:
        for a in db.scalars(
            select(Attempt).where(
                Attempt.id.in_(attempt_ids),
                Attempt.user_id == user_id,
                Attempt.status == "saved_awaiting_evaluation",
            )
        ):
            a.last_evaluation_error = reason
        db.commit()
