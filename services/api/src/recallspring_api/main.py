"""FastAPI application factory. Run locally: ``uvicorn recallspring_api.main:app --host 127.0.0.1 --port 4318``."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from . import __version__, errors, web
from .access_log import RedactWords
from .ai.siwc import RedactCallbackQuery
from .api import (
    attempts,
    auth,
    chatgpt,
    connector,
    courses,
    explanations,
    exports,
    facts,
    focus,
    grading,
    health,
    imports,
    learning,
    library,
    my_drive,
    notes,
    oauth,
    organise,
    overview,
    proposals,
    questions,
    restore,
    reviews,
    server,
    settings,
    sources,
    study,
    transcription,
)
from .body_limit import BodyLimit, spool_uploads_to
from .config import get_settings
from .db import get_engine
from .proxy_check import ProxyCheck
from .runtime import quiet_http_clients
from .security import LoginRateLimiter
from .services import recovery, second_step

API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await run_in_threadpool(recovery.activate, get_engine())
    yield


def create_app() -> FastAPI:
    config = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    quiet_http_clients()
    dev = config.environment != "production"
    app = FastAPI(
        title="RecallSpring API",
        version=__version__,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs" if dev else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.login_limiter = LoginRateLimiter(config.login_max_failures, config.login_failure_window_seconds)
    # Per account across addresses (ADR-016 §10): password sign-in only.
    app.state.account_limiter = LoginRateLimiter(config.login_account_max_failures, config.login_failure_window_seconds)
    # Wrong codes of the second step, per account (services/second_step.py).
    app.state.second_step_limiter = LoginRateLimiter(second_step.PER_ACCOUNT, second_step.WINDOW_SECONDS)
    app.state.invitation_request_limiter = LoginRateLimiter(max_failures=5, window_seconds=3600)
    app.state.forgot_password_limiter = LoginRateLimiter(max_failures=5, window_seconds=3600)
    app.state.sign_up_limiter = LoginRateLimiter(max_failures=5, window_seconds=3600)
    app.state.check_limiter = LoginRateLimiter(max_failures=60, window_seconds=3600)  # tasks for the browser check
    # Sign-in names somebody signing up found taken: plenty to find a free one, too few to list who is here.
    app.state.taken_name_limiter = LoginRateLimiter(max_failures=20, window_seconds=3600)
    errors.install(app)
    app.add_middleware(ProxyCheck)  # warns the operator about an untrusted proxy (proxy_check.py, 2026-12-10)
    app.add_middleware(BodyLimit)  # bodies bounded, and big ones only from signed-in callers (2026-12-06)
    spool_uploads_to(config.storage_dir / "tmp")  # not /tmp: in Docker a small memory-backed tmpfs
    logging.getLogger("uvicorn.access").addFilter(RedactCallbackQuery())
    logging.getLogger("uvicorn.access").addFilter(RedactWords())
    modules = (
        health,
        auth,
        courses,
        sources,
        notes,
        explanations,
        exports,
        my_drive,
        study,
        questions,
        attempts,
        reviews,
        settings,
        server,
        restore,
        overview,
        organise,
        library,
        imports,
        proposals,
        chatgpt,
        grading,
        focus,
        facts,
        learning,
        transcription,
        connector,
        oauth,
    )
    for module in modules:
        app.include_router(module.router, prefix=API_PREFIX)
    # At the root, as the MCP authorization specification expects (ADR-016 §9); before the web app's catch-all.
    app.include_router(oauth.root_router)
    # Last: the web app's catch-all route must not shadow API routes.
    web.install(app, config.web_dist, API_PREFIX)
    return app


app = create_app()
