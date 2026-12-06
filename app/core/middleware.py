import time
import uuid

import sentry_sdk
import structlog
from redis.exceptions import RedisError
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import AppError, error_response
from app.core.network import client_ip
from app.core.resources import Resources

log = structlog.get_logger()

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
UNLIMITED_PATHS = frozenset({"/health"})


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status = 500

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            log.info(
                "request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )


class ErrorBoundaryMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def track_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, track_send)
        except Exception as error:
            if response_started:
                raise
            sentry_sdk.capture_exception(error)
            if isinstance(error, RedisError):
                log.error("redis_unavailable", error=type(error).__name__)
                response = error_response(
                    503, "service_unavailable", "The service is unavailable. Try again."
                )
            else:
                log.exception("unhandled_error")
                response = error_response(500, "internal_error", "Something went wrong.")
            await response(scope, receive, send)


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp, resources: Resources) -> None:
        self.app = app
        self.resources = resources

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in UNLIMITED_PATHS:
            await self.app(scope, receive, send)
            return

        settings = self.resources.settings
        address = client_ip(Request(scope), settings.client_ip_header) or "unknown"
        try:
            await self.resources.limiter.hit("ip", address, settings.requests_per_minute_per_ip, 60)
        except AppError as error:
            response = error_response(
                error.status_code, error.code, error.message, headers=error.headers
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
