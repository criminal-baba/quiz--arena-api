from typing import Literal

from fastapi import Response

from app.models import SessionKind

SESSION_COOKIES = {SessionKind.PLAYER: "qa_session", SessionKind.ADMIN: "qa_admin_session"}
CSRF_COOKIES = {SessionKind.PLAYER: "qa_csrf", SessionKind.ADMIN: "qa_admin_csrf"}
COOKIE_PATHS = {SessionKind.PLAYER: "/", SessionKind.ADMIN: "/admin"}
COOKIE_SAMESITE: dict[SessionKind, Literal["lax", "strict"]] = {
    SessionKind.PLAYER: "lax",
    SessionKind.ADMIN: "strict",
}


def _set_cookie(
    response: Response,
    name: str,
    value: str,
    kind: SessionKind,
    secure: bool,
    max_age: int | None,
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path=COOKIE_PATHS[kind],
        secure=secure,
        httponly=True,
        samesite=COOKIE_SAMESITE[kind],
    )


def set_session_cookie(
    response: Response, kind: SessionKind, token: str, max_age: int, secure: bool
) -> None:
    _set_cookie(response, SESSION_COOKIES[kind], token, kind, secure, max_age)


def set_csrf_cookie(response: Response, kind: SessionKind, nonce: str, secure: bool) -> None:
    _set_cookie(response, CSRF_COOKIES[kind], nonce, kind, secure, None)


def clear_session_cookie(response: Response, kind: SessionKind, secure: bool) -> None:
    response.delete_cookie(
        SESSION_COOKIES[kind],
        path=COOKIE_PATHS[kind],
        secure=secure,
        httponly=True,
        samesite=COOKIE_SAMESITE[kind],
    )
