"""ASGI application factory."""

import logging
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from arq.connections import ArqRedis
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from coach.ai.llm_client import AnthropicLLMClient
from coach.core.config import Settings, get_settings
from coach.core.logging import configure_logging
from coach.core.ratelimit import Limits
from coach.db.session import create_engine, create_sessionmaker
from coach.web.account import router as account_router
from coach.web.admin import router as admin_router
from coach.web.chat import router as chat_router
from coach.web.google_auth import build_client
from coach.web.google_auth import router as google_router
from coach.web.pages import router as pages_router
from coach.web.routes import router
from coach.web.templating import render
from coach.workers.queue import connect, enqueue

SECURITY_HEADERS = {
    # data: images are Bootstrap's inline form icons
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}
# Only over HTTPS; a year, so browsers never fall back to plain HTTP.
HSTS = "max-age=31536000"
ERROR_KEYS = {403: "error.forbidden", 404: "error.not_found"}
HTTP_TIMEOUT_SECONDS = 30
logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json_lines=settings.app_env == "prod")
    engine = create_engine(settings)
    http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)
    queue: list[ArqRedis] = []

    async def enqueue_job(job: str, *args: Any) -> None:
        """Connects on first use, so the site still works while Redis is down."""
        if not queue:
            queue.append(await connect(settings))
        await enqueue(queue[0], job, *args)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await http.aclose()
        if queue:
            await queue[0].aclose()
        await engine.dispose()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    app.state.http = http
    app.state.enqueue = enqueue_job
    app.state.limits = Limits()
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "web/static"), "static")
    app.state.llm = AnthropicLLMClient(settings) if settings.anthropic_api_key else None
    app.include_router(router)
    app.include_router(pages_router)
    app.include_router(chat_router)
    app.include_router(admin_router)
    app.include_router(account_router)
    app.include_router(google_router)
    app.state.google = build_client(settings)
    if settings.oauth_state_secret is not None:
        # Holds only OAuth state and a pending Google signup, for ten minutes.
        app.add_middleware(
            SessionMiddleware,
            secret_key=settings.oauth_state_secret.get_secret_value(),
            session_cookie="coach_oauth",
            max_age=600,
            same_site="lax",
            https_only=settings.cookie_secure,
        )

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            response = await call_next(request)
        except Exception as error:
            # Exception messages can carry SQL parameters or user text, so only the type,
            # the route and the stack frames are logged, never the message.
            frames = "".join(traceback.format_tb(error.__traceback__))
            logger.error("unhandled %s on %s:%s", type(error).__name__, request.url.path, frames)
            response = render(request, "error.html", None, {"error": "error.generic"}, 500)
        response.headers.update(SECURITY_HEADERS)
        if settings.cookie_secure:
            response.headers["Strict-Transport-Security"] = HSTS
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        if 300 <= exc.status_code < 400:
            return Response(status_code=exc.status_code, headers=exc.headers)
        key = ERROR_KEYS.get(exc.status_code, "error.generic")
        return render(request, "error.html", None, {"error": key}, exc.status_code)

    return app
