from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.cookies import CSRF_COOKIES, SESSION_COOKIES
from app.core.errors import error_response
from app.core.security import same_text, sign
from app.models import SessionKind

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "x-csrf-token"


def kind_for_path(path: str) -> SessionKind:
    if path == "/admin" or path.startswith("/admin/"):
        return SessionKind.ADMIN
    return SessionKind.PLAYER


def token_for_session(secret: str, kind: SessionKind, session_token: str) -> str:
    return sign(secret, "csrf", kind, "session", session_token)


def token_for_anonymous(secret: str, kind: SessionKind, nonce: str) -> str:
    return sign(secret, "csrf", kind, "anonymous", nonce)


class CsrfMiddleware:
    def __init__(self, app: ASGIApp, secret: str, allowed_origins: list[str]) -> None:
        self.app = app
        self.secret = secret
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        origin = request.headers.get("origin")
        if origin is not None and origin not in self.allowed_origins:
            response = error_response(403, "origin_not_allowed", "This origin is not allowed.")
            await response(scope, receive, send)
            return

        if not self._has_valid_token(request, kind_for_path(scope["path"])):
            response = error_response(403, "csrf_failed", "The CSRF token is missing or wrong.")
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)

    def _has_valid_token(self, request: Request, kind: SessionKind) -> bool:
        provided = request.headers.get(CSRF_HEADER)
        if not provided:
            return False
        session_token = request.cookies.get(SESSION_COOKIES[kind])
        if session_token:
            return same_text(provided, token_for_session(self.secret, kind, session_token))
        nonce = request.cookies.get(CSRF_COOKIES[kind])
        if nonce:
            return same_text(provided, token_for_anonymous(self.secret, kind, nonce))
        return False
