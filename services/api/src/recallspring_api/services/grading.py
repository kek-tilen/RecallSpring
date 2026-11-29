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
from ..ai import keys, openai_compat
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
from ..models import AiGradingSettings, AiUsageLedger, Assessment, Attempt, Question, User
from . import attempts as attempt_svc
from .events import audit, learning_event
from .ownership import owned
from .reviews import concept_ids_for_question, recompute
from .sources import parse_refs, sections_in_course

log = logging.getLogger(__name__)

MODES = ("right_away", "when_asked", "assistant")
RUBRIC_VERSION = f"app-{EVALUATION_PROMPT_VERSION}"
# Pauses before the two retries of a busy or unreachable provider (tests set them to 0).
RETRY_DELAYS: tuple[float, ...] = (2.0, 6.0)
# Rough characters per token, kept low on purpose: the reservation must never be smaller than the real cost.
CHARS_PER_TOKEN = 2.0
CENT = Decimal("0.01")  # the limit is kept in whole cents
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
}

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
    "photos_need_assistant": "Answers with photos are graded by your assistant for now.",
}


def price_for(model: str | None) -> tuple[float, float] | None:
    name = (model or "").lower()
    best = max((k for k in PRICES if name.startswith(k)), key=len, default=None)
    return PRICES[best] if best else None


def label(provider: str | None) -> str | None:
    return openai_compat.LABELS.get(provider or "", provider)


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
    usd = (
        Decimal(input_tokens) * Decimal(row.price_in_per_mtok)
        + Decimal(output_tokens) * Decimal(row.price_out_per_mtok)
    ) / Decimal(1_000_000)
    return usd.quantize(Decimal("0.000001"))


def largest_cost(row: AiGradingSettings, request: StructuredRequest) -> Decimal:
    chars = len(request.instructions) + len(request.input_text) + len(json.dumps(request.json_schema))
    return cost(row, math.ceil(chars / CHARS_PER_TOKEN), get_settings().grading_max_output_tokens)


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


def view(db: Session, user: User) -> dict[str, Any]:
    row = settings_row(db, user.id)
    allow_private = get_settings().grading_allow_private_urls
    if row is None:
        return {"configured": False, "providers": list(openai_compat.PROVIDERS), "allow_private_urls": allow_private}
    spent = month_spent(db, user)
    each = per_answer(db, user, row)
    return {
        "configured": True,
        "providers": list(openai_compat.PROVIDERS),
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
        "reason": REASONS.get(row.last_error or ""),
        "tested_at": row.tested_at.isoformat() if row.tested_at else None,
        "month_spent_usd": float(spent),
        "limit_reached": spent + each > Decimal(row.monthly_limit_usd),
        "near_limit": spent >= Decimal(row.monthly_limit_usd) * Decimal("0.8"),
        "per_answer_usd": float(each),
    }


def _provider(row: AiGradingSettings, api_key: str) -> openai_compat.OpenAICompatibleProvider:
    s = get_settings()
    return openai_compat.OpenAICompatibleProvider(
        row.provider,
        row.base_url,
        row.model,
        api_key,
        timeout=s.grading_timeout_seconds,
        max_output=s.grading_max_output_tokens,
    )


TEST_QUESTION = "Name the process by which plants turn light into chemical energy."
TEST_ANSWER = "Photosynthesis."


async def test_and_save(
    user_id: uuid.UUID, values: dict[str, Any], api_key: str | None, request_id: str
) -> dict[str, Any]:
    """Check the connection with one tiny grading request, then store the settings (and the key, only if it
    worked). Prices: the ones given, else the list price of the model the provider reported; neither → 422."""
    s = get_settings()
    provider = values["provider"]
    if provider not in openai_compat.PROVIDERS:
        raise ApiError(422, "unknown_provider", "Choose Azure OpenAI or Other (OpenAI-compatible).")
    try:
        base_url = openai_compat.normalize_url(provider, values["base_url"], s.grading_allow_private_urls)
    except openai_compat.UrlRefused as exc:
        raise ApiError(422, "grading_url_refused", str(exc)) from exc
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
    if key is None and provider == "azure_openai":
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
    request = build_evaluation_request(
        model=model,
        question_prompt=TEST_QUESTION,
        bloom_level=1,
        expected_points=["Photosynthesis"],
        answer_text=TEST_ANSWER,
        answer_mode="closed_notes",
        sources=[],
    )
    request = _strict(request)
    started = clock.now()
    try:
        result = await _provider(row, key or "").generate_structured(request)
    except ProviderError as exc:
        _audit_test(user_id, provider, model, exc.code, request_id, usage=getattr(exc, "usage", None))
        message = REASONS.get(exc.code, "The test request failed.").split(". Your answer")[0] + "."
        raise ApiError(422, "grading_test_failed", f"Test failed: {message}", {"reason": exc.code}) from exc
    reported = result.model
    prices_given = values.get("price_in_per_mtok") is not None and values.get("price_out_per_mtok") is not None
    if not prices_given:
        known = price_for(reported) or price_for(model)
        if known is None:
            raise ApiError(
                422,
                "grading_price_missing",
                f"The test worked ({reported}). Enter its price per million tokens from your provider's price page.",
                {"reported_model": reported},
            )
        row.price_in_per_mtok, row.price_out_per_mtok = Decimal(str(known[0])), Decimal(str(known[1]))

    def store() -> dict[str, Any]:
        with new_session() as db:
            user = db.get(User, user_id)
            assert user is not None
            current = settings_row(db, user_id, lock=True)
            before = _audit_values(current) if current else None
            target = current or AiGradingSettings(user_id=user_id)
            if current is None:
                db.add(target)
            for attr in ("provider", "base_url", "model", "price_in_per_mtok", "price_out_per_mtok"):
                setattr(target, attr, getattr(row, attr))
            target.monthly_limit_usd = row.monthly_limit_usd
            target.mode = row.mode
            target.reported_model = reported
            target.state, target.last_error, target.tested_at = "working", None, clock.now()
            if api_key:
                keys.save(user_id, key or "")
                target.key_hint = keys.hint(key or "")
            db.flush()
            db.add(
                AiUsageLedger(
                    user_id=user_id,
                    provider=row.provider,
                    model=reported,
                    task="test",
                    input_tokens=result.usage.input_tokens if result.usage else 0,
                    output_tokens=result.usage.output_tokens if result.usage else 0,
                    cost_usd=cost(target, result.usage.input_tokens, result.usage.output_tokens)
                    if result.usage
                    else Decimal(0),
                    outcome="ok",
                    created_at=clock.now(),
                )
            )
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


def _audit_values(row: AiGradingSettings) -> dict[str, Any]:
    return {
        "provider": row.provider,
        "base_url": row.base_url,
        "model": row.model,
        "price_in_per_mtok": float(row.price_in_per_mtok),
        "price_out_per_mtok": float(row.price_out_per_mtok),
        "monthly_limit_usd": float(row.monthly_limit_usd),
        "mode": row.mode,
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


def change_options(db: Session, ctx: WriteCtx, mode: str | None, limit: float | None) -> AiGradingSettings:
    row = settings_row(db, ctx.user.id, lock=True)
    if row is None:
        raise ApiError(404, "grading_not_set_up", "Grading in the app is not set up.")
    before = _audit_values(row)
    if mode is not None:
        row.mode = mode
    if limit is not None:
        row.monthly_limit_usd = Decimal(str(limit)).quantize(CENT)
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


async def evaluate(user_id: uuid.UUID, attempt_id: uuid.UUID, request_id: str, ctx: WriteCtx | None) -> JSONResponse:
    """Grade one saved answer, safe to retry; never two grades. Phase 1 claims the answer (and reserves the cost) in
    its own transaction, phase 2 calls the provider outside any transaction, phase 3 validates and appends the
    assessment (or releases the claim). The learner's own key is used when set up; otherwise the server's
    development provider (mock), if any. ``ctx`` is None for grading on save (no idempotency record)."""
    settings = get_settings()
    api_key = await run_in_threadpool(keys.load, user_id)

    def claim() -> tuple[JSONResponse | None, dict[str, Any] | None]:
        with new_session() as db:
            if ctx is not None and (replay := replay_if_seen(db, ctx, None)):
                return replay, None
            user = db.get(User, user_id)
            assert user is not None
            row = settings_row(db, user_id, lock=True) if api_key else None
            provider: LLMProvider
            if row is not None and api_key:
                provider, model = _provider(row, api_key), row.model
            elif settings.ai_evaluation_provider == "mock":
                row = None
                provider, model = MockProvider(settings.mock_ai_behavior), "mock-deterministic-v1"
            else:
                raise ApiError(
                    409,
                    "ai_not_configured",
                    "No in-app AI provider is configured for evaluation.",
                    {"reason": "ai_not_configured"},
                )
            attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
            if row is not None and attempt.photo_ids:
                raise ApiError(409, "photos_need_assistant", REASONS["photos_need_assistant"])
            if attempt.status == "evaluated":  # idempotent, no second grade
                return JSONResponse(attempt_svc.attempt_view(db, attempt)), None
            question = db.get(Question, attempt.question_id)
            assert question is not None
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
            entry_id = None
            if row is not None:
                request = _strict(request)
                try:
                    entry_id = _reserve(db, user, row, request, "evaluation", attempt.id).id
                except ApiError as exc:
                    db.rollback()
                    attempt = owned(db, Attempt, attempt_id, user_id, for_update=True)
                    attempt.last_evaluation_error = exc.code
                    db.commit()
                    raise
            claimed_at = attempt_svc.claim_evaluation(db, attempt, settings.ai_evaluation_lease_seconds)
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
                "row": _detached(row),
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
                attempt_svc.release_failed_claim(db, attempt, job["claimed_at"], failure, request_id)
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
    for attempt_id in todo:
        try:
            await evaluate(user_id, attempt_id, request_id, None)
        except ApiError as exc:
            if exc.code in ("grading_limit_reached", "ai_not_configured"):
                break
            if exc.code == "evaluation_unavailable" and (exc.details or {}).get("reason") in (
                "ai_key_rejected",
                "ai_provider_quota",
                "ai_model_not_found",
                "ai_unsupported",
            ):
                break
        except Exception:  # noqa: BLE001 - the answer stays saved and waiting; never lose the rest of the queue
            log.exception("grading on save failed")
