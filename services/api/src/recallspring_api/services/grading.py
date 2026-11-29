"""Grading in the app with the learner's own key (2026-11-29, docs/04 → Grading in the app).

What it guarantees:

* The answer is saved before any model sees it (the attempt exists before ``evaluate`` can run).
* A call is sent only while the month's spending plus the largest cost this call can have stays within the learner's
  monthly limit; the reservation is written in the same transaction that claims the answer, under a lock on the
  settings row, so two calls at once cannot pass the limit together.
* Nothing ever switches to another model or provider. A failure leaves the answer waiting, with a short reason.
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
from ..models import AiGradingModel, AiGradingSettings, AiUsageLedger, Assessment, Attempt, Question, User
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
# Several models (2026-11-29): at most this many per learner; the harder-question rule applies from this Bloom level.
MAX_MODELS = 10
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
}


def price_for(model: str | None) -> tuple[float, float] | None:
    name = (model or "").lower()
    best = max((k for k in PRICES if name.startswith(k)), key=len, default=None)
    return PRICES[best] if best else None


def label(provider: str | None) -> str | None:
    return {**openai_compat.LABELS, **anthropic_api.LABELS}.get(provider or "", provider)


def _reason(row: AiGradingSettings) -> str | None:
    reason = REASONS.get(row.last_error or "")
    if reason and row.last_error == "ai_provider_quota" and row.provider == "anthropic_api":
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
    db: Session, user: User, row: AiGradingSettings, request: StructuredRequest, task: str, attempt_id: uuid.UUID | None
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


# --------------------------------------------------------------------------- settings


def settings_row(db: Session, user_id: uuid.UUID, lock: bool = False) -> AiGradingSettings | None:
    return db.get(AiGradingSettings, user_id, with_for_update=lock)


def models_of(db: Session, user_id: uuid.UUID) -> list[AiGradingModel]:
    return list(
        db.scalars(
            select(AiGradingModel)
            .where(AiGradingModel.user_id == user_id)
            .order_by(AiGradingModel.created_at, AiGradingModel.model)
        )
    )


def _own_model(db: Session, user_id: uuid.UUID, model_id: uuid.UUID) -> AiGradingModel:
    m = db.get(AiGradingModel, model_id)
    if m is None or m.user_id != user_id:
        raise ApiError(404, "grading_model_not_found", "This model is not in your grading settings.")
    return m


def choose_model(
    db: Session, row: AiGradingSettings, bloom_level: int, model_id: uuid.UUID | None = None
) -> tuple[AiGradingSettings, str | None]:
    """The connection with the model for this answer: the one asked for (Grade again with…), else the model for
    harder questions when the rule is on and the question is Bloom 4-5, else the default. A detached copy for one
    call; its prices are the chosen model's. Also the model's thinking (Claude), None for the default."""
    m = None
    if model_id is not None:
        m = _own_model(db, row.user_id, model_id)
    elif row.harder_model_id is not None and bloom_level >= HARDER_FROM_LEVEL:
        m = db.get(AiGradingModel, row.harder_model_id)
    if m is None and row.default_model_id is not None:
        m = db.get(AiGradingModel, row.default_model_id)
    call = _detached(row)
    assert call is not None
    if m is not None:
        call.model, call.reported_model = m.model, m.reported_model
        call.price_in_per_mtok, call.price_out_per_mtok = m.price_in_per_mtok, m.price_out_per_mtok
    return call, (m.effort if m is not None else None)


def view(db: Session, user: User) -> dict[str, Any]:
    row = settings_row(db, user.id)
    allow_private = get_settings().grading_allow_private_urls
    if row is None:
        return {"configured": False, "providers": list(PROVIDERS), "allow_private_urls": allow_private}
    spent = month_spent(db, user)
    each = per_answer(db, user, row)
    return {
        "configured": True,
        "providers": list(PROVIDERS),
        "allow_private_urls": allow_private,
        "provider": row.provider,
        "provider_label": label(row.provider),
        "base_url": row.base_url,
        "model": row.model,
        "reported_model": row.reported_model,
        "price_in_per_mtok": float(row.price_in_per_mtok),
        "price_out_per_mtok": float(row.price_out_per_mtok),
        "monthly_limit_usd": float(row.monthly_limit_usd),
        "mode": row.mode,
        "key_hint": row.key_hint,
        "has_key": keys.load(user.id) is not None,
        "state": row.state,
        "last_error": row.last_error,
        "reason": _reason(row),
        "tested_at": row.tested_at.isoformat() if row.tested_at else None,
        "month_spent_usd": float(spent),
        "limit_reached": spent + each > Decimal(row.monthly_limit_usd),
        "near_limit": spent >= Decimal(row.monthly_limit_usd) * Decimal("0.8"),
        "per_answer_usd": float(each),
        "default_model_id": str(row.default_model_id) if row.default_model_id else None,
        "harder_model_id": str(row.harder_model_id) if row.harder_model_id else None,
        "models": [
            {
                "id": str(m.id),
                "model": m.model,
                "reported_model": m.reported_model,
                "price_in_per_mtok": float(m.price_in_per_mtok),
                "price_out_per_mtok": float(m.price_out_per_mtok),
                "per_answer_usd": float(per_answer_with(db, user, m)),
                "is_default": m.id == row.default_model_id,
                # Claude only: how much it thinks before grading; None elsewhere.
                "effort": (m.effort or anthropic_api.DEFAULT_EFFORT) if is_claude(row.provider) else None,
            }
            for m in models_of(db, user.id)
        ],
    }


def _provider(row: AiGradingSettings, api_key: str, effort: str | None = None) -> Any:
    """The adapter for the learner's connection: Claude through Anthropic's SDK, everything else through the
    OpenAI-compatible one. Never another provider than the row names."""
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
    )


def _normalize_url(provider: str, raw: str | None) -> str:
    s = get_settings()
    try:
        if is_claude(provider):
            return anthropic_api.normalize_url(provider, raw)
        return openai_compat.normalize_url(provider, raw or "", s.grading_allow_private_urls)
    except (openai_compat.UrlRefused, anthropic_api.UrlRefused) as exc:
        raise ApiError(422, "grading_url_refused", str(exc)) from exc


TEST_QUESTION = "Name the process by which plants turn light into chemical energy."
TEST_ANSWER = "Photosynthesis."


async def test_and_save(
    user_id: uuid.UUID, values: dict[str, Any], api_key: str | None, request_id: str
) -> dict[str, Any]:
    """Check the connection with one tiny grading request, then store the settings (and the key, only if it
    worked). Prices: the ones given, else the list price of the model the provider reported; neither → 422."""
    provider = values["provider"]
    if provider not in PROVIDERS:
        raise ApiError(422, "unknown_provider", "Choose one of the providers in the list.")
    base_url = _normalize_url(provider, values.get("base_url"))
    model = (values.get("model") or "").strip()
    if not model or len(model) > 120:
        raise ApiError(422, "grading_model_missing", "Enter the deployment name (Azure) or the model.")
    if api_key is not None and (len(api_key.strip()) > keys.MAX_KEY_CHARS or not api_key.strip()):
        raise ApiError(422, "grading_key_invalid", "Paste the key exactly as the provider shows it.")

    def current() -> tuple[str | None, str | None, str | None]:
        with new_session() as db:
            existing = settings_row(db, user_id)
            return (existing.mode, existing.provider, existing.base_url) if existing else (None, None, None)

    mode_now, provider_now, url_now = await run_in_threadpool(current)
    saved_key = await run_in_threadpool(keys.load, user_id)
    # The saved key goes only where it went before: a new provider or address needs the key pasted again.
    if api_key is None and saved_key is not None and (provider != provider_now or base_url != url_now):
        raise ApiError(422, "grading_key_missing", "Paste the key for this address.")
    key = api_key.strip() if api_key else saved_key
    if key is None and (provider == "azure_openai" or is_claude(provider)):
        raise ApiError(422, "grading_key_missing", "Paste your key.")

    row = AiGradingSettings(
        user_id=user_id,
        provider=provider,
        base_url=base_url,
        model=model,
        price_in_per_mtok=Decimal(str(values.get("price_in_per_mtok") or 0)),
        price_out_per_mtok=Decimal(str(values.get("price_out_per_mtok") or 0)),
        monthly_limit_usd=Decimal(str(values["monthly_limit_usd"])).quantize(CENT),
        mode=values.get("mode") or mode_now or "right_away",
        state="working",
    )
    started = clock.now()
    result = await _try(row, key or "", values, user_id, request_id)
    reported = result.model

    def store() -> dict[str, Any]:
        with new_session() as db:
            user = db.get(User, user_id)
            assert user is not None
            current = settings_row(db, user_id, lock=True)
            before = _audit_values(current) if current else None
            target = current or AiGradingSettings(user_id=user_id)
            moved = current is not None and (current.provider != row.provider or current.base_url != row.base_url)
            if moved:  # the other models were deployments at the old address
                target.default_model_id = target.harder_model_id = None
                db.flush()
                for other in models_of(db, user_id):
                    db.delete(other)
                db.flush()
            for attr in ("provider", "base_url"):
                setattr(target, attr, getattr(row, attr))
            target.monthly_limit_usd = row.monthly_limit_usd
            target.mode = row.mode
            target.state, target.last_error, target.tested_at = "working", None, clock.now()
            if api_key:
                keys.save(user_id, key or "")
                target.key_hint = keys.hint(key or "")
            chosen = _upsert_model(db, user_id, row, reported)
            _make_default(target, chosen)
            if target.harder_model_id == chosen.id:
                target.harder_model_id = None
            if current is None:
                db.add(target)
            db.flush()
            _ledger_test(db, user_id, row, result)
            audit(
                db,
                actor_id=user_id,
                action="ai.grading_key_added" if api_key else "ai.grading_settings_changed",
                details={
                    "before": before,
                    "after": _audit_values(target),
                    "reported_model": reported,
                    "test_ms": int((clock.now() - started).total_seconds() * 1000),
                },
                request_id=request_id,
            )
            db.commit()
            return view(db, user)

    return await run_in_threadpool(store)


async def _try(row: AiGradingSettings, key: str, values: dict[str, Any], user_id: uuid.UUID, request_id: str) -> Any:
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
            await run_in_threadpool(_ledger_unsaved_test, user_id, row.provider, billed_as, usage, prices, exc.code)
        message = REASONS.get(exc.code, "The test request failed.").split(". Your answer")[0] + "."
        raise ApiError(422, "grading_test_failed", f"Test failed: {message}", {"reason": exc.code}) from exc
    reported = result.model
    prices = _given_or_list(values, reported, row.model)
    if prices is None:
        if result.usage is not None:
            billed_as = reported or row.model
            await run_in_threadpool(
                _ledger_unsaved_test, user_id, row.provider, billed_as, result.usage, None, "price_missing"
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
) -> None:
    """A test the provider billed although nothing was saved (2026-11-29): its tokens count towards the monthly
    limit like every other call. Without a price it costs 0 until the learner enters one (``_ledger_test``)."""
    with new_session() as db:
        db.add(
            AiUsageLedger(
                user_id=user_id,
                provider=provider,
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


def _ledger_test(db: Session, user_id: uuid.UUID, row: AiGradingSettings, result: Any) -> None:
    usage = result.usage
    billed_as = (result.model or row.model)[:120]
    db.add(
        AiUsageLedger(
            user_id=user_id,
            provider=row.provider,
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


def _upsert_model(db: Session, user_id: uuid.UUID, row: AiGradingSettings, reported: str | None) -> AiGradingModel:
    """The model ``row`` names, created or updated with the prices and reported model from its test."""
    m = db.scalar(select(AiGradingModel).where(AiGradingModel.user_id == user_id, AiGradingModel.model == row.model))
    if m is None:
        m = AiGradingModel(user_id=user_id, model=row.model, created_at=clock.now())
        db.add(m)
    m.price_in_per_mtok, m.price_out_per_mtok = row.price_in_per_mtok, row.price_out_per_mtok
    m.reported_model, m.tested_at = reported, clock.now()
    db.flush()
    return m


def _make_default(target: AiGradingSettings, m: AiGradingModel) -> None:
    """The default model; its name and prices are also kept on the settings row (the previous version reads them)."""
    target.default_model_id = m.id
    target.model, target.reported_model = m.model, m.reported_model
    target.price_in_per_mtok, target.price_out_per_mtok = m.price_in_per_mtok, m.price_out_per_mtok


def _audit_values(row: AiGradingSettings) -> dict[str, Any]:
    return {
        "provider": row.provider,
        "base_url": row.base_url,
        "model": row.model,
        "price_in_per_mtok": float(row.price_in_per_mtok),
        "price_out_per_mtok": float(row.price_out_per_mtok),
        "monthly_limit_usd": float(row.monthly_limit_usd),
        "mode": row.mode,
        "harder_model_id": str(row.harder_model_id) if row.harder_model_id else None,
    }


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
    """``set_harder``: change the rule for harder questions; ``harder`` None turns it off."""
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
            _own_model(db, ctx.user.id, harder)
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
    """Deletes the key file and the settings; grades already given and the ledger stay."""
    row = settings_row(db, ctx.user.id, lock=True)
    keys.delete(ctx.user.id)
    if row is not None:
        audit(
            db,
            actor_id=ctx.user.id,
            action="ai.grading_key_removed",
            details={"provider": row.provider, "model": row.model, "key_hint": row.key_hint},
            request_id=ctx.request_id,
        )
        db.delete(row)
        db.flush()
    for m in models_of(db, ctx.user.id):
        db.delete(m)
    db.flush()


async def add_model(user_id: uuid.UUID, values: dict[str, Any], request_id: str) -> dict[str, Any]:
    """Another model through the same connection and key, tested first (2026-11-29)."""
    name = (values.get("model") or "").strip()
    if not name or len(name) > 120:
        raise ApiError(422, "grading_model_missing", "Enter the deployment name (Azure) or the model.")

    def current() -> AiGradingSettings | None:
        with new_session() as db:
            row = settings_row(db, user_id)
            if row is None:
                return None
            have = models_of(db, user_id)
            if any(m.model == name for m in have):
                raise ApiError(409, "grading_model_exists", "This model is already in your list.")
            if len(have) >= MAX_MODELS:
                raise ApiError(409, "grading_too_many_models", f"At most {MAX_MODELS} models.")
            return _detached(row)

    row = await run_in_threadpool(current)
    key = await run_in_threadpool(keys.load, user_id)
    if row is None or key is None:
        raise ApiError(409, "grading_not_set_up", "Add your key in Settings › Assistants first.")
    row.model = name
    result = await _try(row, key, values, user_id, request_id)

    def store() -> dict[str, Any]:
        with new_session() as db:
            user = db.get(User, user_id)
            assert user is not None
            settings_row(db, user_id, lock=True)
            m = _upsert_model(db, user_id, row, result.model)
            _ledger_test(db, user_id, row, result)
            audit(
                db,
                actor_id=user_id,
                action="ai.grading_model_added",
                details={"model": m.model, "reported_model": m.reported_model, **_prices(m)},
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
    """A model's prices or thinking (Claude), or make it the default (no test: the model was tested when it was
    added)."""
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    m = _own_model(db, ctx.user.id, model_id)
    before = {**_prices(m), "default": m.id == row.default_model_id}
    if price_in is not None:
        m.price_in_per_mtok = Decimal(str(price_in))
    if price_out is not None:
        m.price_out_per_mtok = Decimal(str(price_out))
    if effort is not None:
        if not is_claude(row.provider) or effort not in anthropic_api.EFFORTS:
            raise ApiError(422, "grading_effort_unsupported", "Thinking can be chosen for Claude models only.")
        m.effort = effort
    if make_default and row.harder_model_id == m.id:
        row.harder_model_id = None
    if make_default or m.id == row.default_model_id:
        _make_default(row, m)  # also keeps the mirrored prices of the default in step
    audit(
        db,
        actor_id=ctx.user.id,
        action="ai.grading_model_changed",
        details={"model": m.model, "before": before, "after": {**_prices(m), "default": m.id == row.default_model_id}},
        request_id=ctx.request_id,
    )
    db.flush()


def remove_model(db: Session, ctx: WriteCtx, model_id: uuid.UUID) -> None:
    """Remove a model that is not the default. Grades given with it stay."""
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    m = _own_model(db, ctx.user.id, model_id)
    if m.id == row.default_model_id:
        raise ApiError(409, "grading_model_is_default", "Make another model the default first.")
    if row.harder_model_id == m.id:
        row.harder_model_id = None
        db.flush()
    audit(
        db,
        actor_id=ctx.user.id,
        action="ai.grading_model_removed",
        details={"model": m.model, "reported_model": m.reported_model},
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
    assessment (or releases the claim). The learner's own key is used when set up; otherwise the server's
    development provider (mock), if any. ``ctx`` is None for grading on save (no idempotency record).

    ``model_id`` (Grade again with…, 2026-11-29): another grade with that model, also for a graded answer; the new
    grade supersedes the earlier one, which stays visible."""
    settings = get_settings()
    api_key = await run_in_threadpool(keys.load, user_id)
    again = model_id is not None

    def claim() -> tuple[JSONResponse | None, dict[str, Any] | None]:
        with new_session() as db:
            if ctx is not None and (replay := replay_if_seen(db, ctx, None)):
                return replay, None
            user = db.get(User, user_id)
            assert user is not None
            row = settings_row(db, user_id, lock=True) if api_key else None
            if again and row is None:
                raise ApiError(409, "grading_not_set_up", "Add your key in Settings › Assistants first.")
            if row is None and settings.ai_evaluation_provider != "mock":
                raise ApiError(
                    409,
                    "ai_not_configured",
                    "No in-app AI provider is configured for evaluation.",
                    {"reason": "ai_not_configured"},
                )
            attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
            if row is not None and attempt.photo_ids:
                raise ApiError(409, "photos_need_assistant", REASONS["photos_need_assistant"])
            if again and not in_app(attempt):
                raise ApiError(
                    409, "not_graded_with_key", "Only answers typed in RecallSpring are graded with your key."
                )
            was_graded = attempt.status == "evaluated"
            if was_graded and not again:  # idempotent, no second grade
                return JSONResponse(attempt_svc.attempt_view(db, attempt)), None
            question = db.get(Question, attempt.question_id)
            assert question is not None
            call: AiGradingSettings | None = None
            provider: LLMProvider
            if row is not None:
                call, effort = choose_model(db, row, question.bloom_level, model_id)
                provider, model = _provider(call, api_key or "", effort), call.model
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
                    entry_id = _reserve(db, user, call, request, "evaluation", attempt.id).id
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
            attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
            if row is not None:
                if failure in ("ai_key_rejected", "ai_model_not_found", "ai_provider_quota", "ai_unsupported"):
                    row.state, row.last_error = "not_working", failure
                elif failure is None:
                    row.state, row.last_error = "working", None
            if failure is not None:
                back_to = "evaluated" if job["was_graded"] else "saved_awaiting_evaluation"
                attempt_svc.release_failed_claim(db, attempt, job["claimed_at"], failure, request_id, back_to)
                db.commit()
                raise ApiError(
                    503,
                    "evaluation_unavailable",
                    REASONS.get(failure, "Answer saved. Feedback is unavailable right now; you can retry later."),
                    {"attempt_id": str(attempt_id), "status": attempt.status, "reason": failure, "retryable": True},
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


def _detached(row: AiGradingSettings | None) -> AiGradingSettings | None:
    """A plain copy of the settings for pricing outside the session."""
    if row is None:
        return None
    return AiGradingSettings(
        user_id=row.user_id,
        provider=row.provider,
        base_url=row.base_url,
        model=row.model,
        price_in_per_mtok=row.price_in_per_mtok,
        price_out_per_mtok=row.price_out_per_mtok,
        monthly_limit_usd=row.monthly_limit_usd,
        mode=row.mode,
        state=row.state,
    )


async def grade_in_turn(user_id: uuid.UUID, attempt_ids: list[uuid.UUID], request_id: str, on_save: bool) -> None:
    """Grade several saved answers one after another (after the response was sent). ``on_save``: only when the
    learner chose "right away". A failure stays on the answer (it waits, with its reason); the limit stops the rest."""

    def eligible() -> list[uuid.UUID]:
        with new_session() as db:
            row = settings_row(db, user_id)
            if row is None or (on_save and row.mode != "right_away"):
                return []
            attempts = db.scalars(select(Attempt).where(Attempt.id.in_(attempt_ids), Attempt.user_id == user_id)).all()
            ok = {a.id for a in attempts if in_app(a) and a.status == "saved_awaiting_evaluation"}
            return [a for a in attempt_ids if a in ok]

    todo = await run_in_threadpool(eligible)
    if not todo or await run_in_threadpool(keys.load, user_id) is None:
        return
    for i, attempt_id in enumerate(todo):
        try:
            await evaluate(user_id, attempt_id, request_id, None)
        except ApiError as exc:
            reason = (exc.details or {}).get("reason") if exc.code == "evaluation_unavailable" else exc.code
            if reason in STOPS_THE_REST:
                # The rest are not sent; each keeps the reason, so the page stops waiting for them.
                await run_in_threadpool(_mark_waiting, user_id, todo[i + 1 :], str(reason))
                break
        except Exception:  # noqa: BLE001 - the answer stays saved and waiting; never lose the rest of the queue
            log.exception("grading on save failed")


# A failure that would happen again for every answer: the rest of a batch is not sent.
STOPS_THE_REST = (
    "grading_limit_reached",
    "ai_not_configured",
    "ai_key_rejected",
    "ai_provider_quota",
    "ai_model_not_found",
    "ai_unsupported",
)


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
