"""Grading in the app with the learner's own key (2026-11-29): Settings › Assistants › Grading in the app, and
"Grade them with my key" for answers that wait. Owner session + CSRF only; connector tokens cannot reach these."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, WriteCtx, commit_with_response, current_ctx, replay_if_seen, write_ctx
from ..errors import ApiError
from ..models import Attempt
from ..services import grading

router = APIRouter(tags=["grading"])

Mode = Literal["right_away", "when_asked", "assistant"]


class GradingSetupIn(BaseModel):
    provider: Literal["azure_openai", "openai", "openai_compatible", "anthropic_api", "foundry_anthropic"]
    # Not needed for the Claude API (one address); required by the others, checked by the service.
    base_url: str = Field(default="", max_length=300)
    model: str = Field(min_length=1, max_length=120)
    # Only when adding or replacing the key; never returned, never stored in the idempotency record.
    api_key: SecretStr | None = None
    price_in_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    price_out_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    # Required on the first setup; left out when changing a connection (the limit is shared and stays).
    monthly_limit_usd: float | None = Field(default=None, ge=0.01, le=1000)
    mode: Mode | None = None
    # The connection to change; left out: the default model's connection (or the first setup).
    connection_id: uuid.UUID | None = None


class ConnectionIn(BaseModel):
    """Another connection with its first model (2026-11-29). It shares the monthly limit and the way of grading."""

    provider: Literal["azure_openai", "openai", "openai_compatible", "anthropic_api", "foundry_anthropic"]
    base_url: str = Field(default="", max_length=300)
    model: str = Field(min_length=1, max_length=120)
    api_key: SecretStr | None = None
    price_in_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    price_out_per_mtok: float | None = Field(default=None, ge=0, le=1000)


class GradingOptionsIn(BaseModel):
    mode: Mode | None = None
    monthly_limit_usd: float | None = Field(default=None, ge=0.01, le=1000)
    # The model for harder questions (Bloom 4-5); null turns the rule off. Left out: unchanged.
    harder_model_id: uuid.UUID | None = None


class ModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    # The connection it is called through; left out: the default model's connection.
    connection_id: uuid.UUID | None = None
    price_in_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    price_out_per_mtok: float | None = Field(default=None, ge=0, le=1000)


class ModelChangeIn(BaseModel):
    price_in_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    price_out_per_mtok: float | None = Field(default=None, ge=0, le=1000)
    make_default: bool = False
    effort: Literal["low", "medium", "high"] | None = None  # Claude only


class GradeAgainIn(BaseModel):
    model_id: uuid.UUID


class GradeIn(BaseModel):
    attempt_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


@router.get("/settings/grading")
def grading_settings(ctx: Ctx = Depends(current_ctx), db: Session = Depends(get_db)) -> dict[str, Any]:
    return grading.view(db, ctx.user)


@router.put("/settings/grading")
async def set_up_grading(payload: GradingSetupIn, ctx: WriteCtx = Depends(write_ctx)) -> dict[str, Any]:
    """Test the connection with one tiny grading request, then save. The key is kept only if the test worked."""
    values = payload.model_dump(exclude={"api_key"})
    key = payload.api_key.get_secret_value() if payload.api_key is not None else None
    return await grading.test_and_save(ctx.user.id, values, key, ctx.request_id)


@router.post("/settings/grading/connections")
async def add_grading_connection(payload: ConnectionIn, ctx: WriteCtx = Depends(write_ctx)) -> dict[str, Any]:
    """Another provider or address with its own key and first model, tested first."""
    values = payload.model_dump(exclude={"api_key"})
    key = payload.api_key.get_secret_value() if payload.api_key is not None else None
    return await grading.add_connection(ctx.user.id, values, key, ctx.request_id)


@router.put("/settings/grading/connections/{connection_id}")
async def change_grading_connection(
    connection_id: uuid.UUID, payload: ConnectionIn, ctx: WriteCtx = Depends(write_ctx)
) -> dict[str, Any]:
    """A connection's new address, key or model, tested first. A new address removes its other models."""
    values = {**payload.model_dump(exclude={"api_key"}), "connection_id": connection_id}
    key = payload.api_key.get_secret_value() if payload.api_key is not None else None
    return await grading.test_and_save(ctx.user.id, values, key, ctx.request_id)


@router.post("/settings/grading/connections/{connection_id}/remove")
def remove_grading_connection(
    connection_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Delete one connection's key and its models (the web app asks first). Grades given with them stay."""
    if replay := replay_if_seen(db, ctx, None):
        return replay
    grading.remove_connection(db, ctx, connection_id)
    return commit_with_response(db, ctx, None, 200, grading.view(db, ctx.user))


@router.put("/settings/grading/options")
def grading_options(
    payload: GradingOptionsIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """When answers are graded, and the monthly limit. Choosing "right away" is the learner's consent that each
    answer they save in RecallSpring is sent to their provider at once."""
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    grading.change_options(
        db,
        ctx,
        payload.mode,
        payload.monthly_limit_usd,
        payload.harder_model_id,
        set_harder="harder_model_id" in payload.model_fields_set,
    )
    return commit_with_response(db, ctx, payload, 200, grading.view(db, ctx.user))


@router.post("/settings/grading/models")
async def add_grading_model(payload: ModelIn, ctx: WriteCtx = Depends(write_ctx)) -> dict[str, Any]:
    """Another model (Azure deployment) through one of the learner's connections and its key; tested first."""
    return await grading.add_model(ctx.user.id, payload.model_dump(), ctx.request_id)


@router.patch("/settings/grading/models/{model_id}")
def change_grading_model(
    model_id: uuid.UUID, payload: ModelChangeIn, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    if replay := replay_if_seen(db, ctx, payload):
        return replay
    grading.change_model(
        db,
        ctx,
        model_id,
        payload.price_in_per_mtok,
        payload.price_out_per_mtok,
        payload.make_default,
        payload.effort,
    )
    return commit_with_response(db, ctx, payload, 200, grading.view(db, ctx.user))


@router.post("/settings/grading/models/{model_id}/remove")
def remove_grading_model(
    model_id: uuid.UUID, ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)
) -> JSONResponse:
    """Remove a model that is not the default. Grades given with it stay."""
    if replay := replay_if_seen(db, ctx, None):
        return replay
    grading.remove_model(db, ctx, model_id)
    return commit_with_response(db, ctx, None, 200, grading.view(db, ctx.user))


@router.post("/attempts/{attempt_id}/grade-again")
async def grade_again(attempt_id: uuid.UUID, payload: GradeAgainIn, ctx: WriteCtx = Depends(write_ctx)) -> JSONResponse:
    """Another grade of an answer typed in RecallSpring, with one of the learner's models. The earlier grade stays
    visible; the newest counts for the next review date."""
    return await grading.evaluate(ctx.user.id, attempt_id, ctx.request_id, ctx, model_id=payload.model_id)


@router.post("/settings/grading/remove")
def remove_grading(ctx: WriteCtx = Depends(write_ctx), db: Session = Depends(get_db)) -> JSONResponse:
    """Delete all stored keys, the connections and the settings (the web app asks first). Grades already given
    stay."""
    if replay := replay_if_seen(db, ctx, None):
        return replay
    grading.remove(db, ctx)
    return commit_with_response(db, ctx, None, 200, grading.view(db, ctx.user))


@router.post("/grading/grade", status_code=202)
async def grade_waiting(payload: GradeIn, background: BackgroundTasks, ctx: WriteCtx = Depends(write_ctx)) -> Any:
    """Grade answers that wait, with the learner's key, one after another after this response. Only answers typed
    in RecallSpring without photos; the others stay with the assistant."""

    def check() -> tuple[list[uuid.UUID], int]:
        from ..db import new_session

        with new_session() as db:
            view = grading.view(db, ctx.user)
            if not view["configured"] or not grading.any_key(db, ctx.user.id):
                raise ApiError(409, "grading_not_set_up", "Add your key in Settings › Assistants first.")
            if view["limit_reached"]:
                raise ApiError(
                    409, "grading_limit_reached", grading.REASONS["grading_limit_reached"].replace(" Your answer", "")
                )
            rows = db.scalars(
                select(Attempt).where(Attempt.id.in_(payload.attempt_ids), Attempt.user_id == ctx.user.id)
            ).all()
            ok = {a.id for a in rows if grading.in_app(a) and a.status == "saved_awaiting_evaluation"}
            # Queued answers lose an earlier failure's reason: the page waits until each is graded or has a new one.
            for a in rows:
                if a.id in ok:
                    a.last_evaluation_error = None
            db.commit()
            return [a for a in dict.fromkeys(payload.attempt_ids) if a in ok], len(payload.attempt_ids) - len(ok)

    queued, skipped = await run_in_threadpool(check)
    if queued:
        background.add_task(grading.grade_in_turn, ctx.user.id, queued, ctx.request_id, False)
    return {"queued": len(queued), "skipped": skipped, "has_key": True}
