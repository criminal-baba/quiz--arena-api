from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.admin.router import auth_router as admin_auth_router
from app.admin.router import protected_router as admin_router
from app.admin.testlogin import router as test_admin_router
from app.auth.guest import router as guest_router
from app.auth.providers import OtpProvider
from app.auth.router import me_router
from app.auth.router import router as auth_router
from app.core.botcheck import BotCheck
from app.core.config import Settings, get_settings
from app.core.csrf import CsrfMiddleware
from app.core.errors import register_error_handlers
from app.core.health import router as health_router
from app.core.logging import configure_logging
from app.core.middleware import (
    ErrorBoundaryMiddleware,
    RateLimitMiddleware,
    RequestContextMiddleware,
)
from app.core.monitoring import configure_monitoring
from app.core.resources import build_resources
from app.game.router import router as results_router
from app.game.websocket import router as game_socket_router
from app.ledger.router import router as coins_router
from app.operations.router import router as notices_router
from app.rooms.router import router as rooms_router


def create_app(
    settings: Settings | None = None,
    *,
    otp_provider: OtpProvider | None = None,
    bot_check: BotCheck | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    configure_monitoring(settings)
    resources = build_resources(settings, otp_provider, bot_check)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await resources.close()

    show_docs = settings.environment != "production"
    app = FastAPI(
        title="Quiz Arena API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if show_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if show_docs else None,
    )
    app.state.resources = resources
    register_error_handlers(app)

    app.add_middleware(
        CsrfMiddleware,
        secret=resources.secret,
        allowed_origins=settings.allowed_origins,
    )
    app.add_middleware(RateLimitMiddleware, resources=resources)
    app.add_middleware(ErrorBoundaryMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.add_middleware(RequestContextMiddleware)

    for router in (
        health_router,
        auth_router,
        me_router,
        coins_router,
        rooms_router,
        results_router,
        notices_router,
        game_socket_router,
        admin_auth_router,
        admin_router,
    ):
        app.include_router(router)
    if settings.guest_login_enabled:
        app.include_router(guest_router)
    if settings.test_admin_enabled:
        app.include_router(test_admin_router)
    return app
