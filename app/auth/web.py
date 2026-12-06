from datetime import UTC, datetime

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.auth.sessions import (
    create_session,
    lifetime_seconds,
    mark_active,
    revoke_session,
)
from app.core.cookies import (
    CSRF_COOKIES,
    SESSION_COOKIES,
    clear_session_cookie,
    set_csrf_cookie,
    set_session_cookie,
)
from app.core.csrf import token_for_anonymous, token_for_session
from app.core.resources import Resources
from app.core.security import new_token
from app.models import SessionKind, User


def issue_csrf_token(
    request: Request, response: Response, resources: Resources, kind: SessionKind
) -> str:
    session_token = request.cookies.get(SESSION_COOKIES[kind])
    if session_token:
        return token_for_session(resources.secret, kind, session_token)
    nonce = request.cookies.get(CSRF_COOKIES[kind])
    if not nonce:
        nonce = new_token()
        set_csrf_cookie(response, kind, nonce, resources.settings.cookie_secure)
    return token_for_anonymous(resources.secret, kind, nonce)


async def sign_in(
    request: Request,
    response: Response,
    db: AsyncSession,
    resources: Resources,
    user: User,
    kind: SessionKind,
    ip_address: str | None,
) -> str:
    previous = request.cookies.get(SESSION_COOKIES[kind])
    await mark_active(db, user.id, datetime.now(UTC))
    if previous:
        await revoke_session(db, previous, kind)
    token = create_session(
        db, user, kind, resources.settings, ip_address, request.headers.get("user-agent")
    )
    if kind is SessionKind.ADMIN:
        record_event(db, "admin.login", actor_user_id=user.id, ip_address=ip_address)
    await db.commit()
    await db.refresh(user)
    set_session_cookie(
        response,
        kind,
        token,
        lifetime_seconds(resources.settings, kind),
        resources.settings.cookie_secure,
    )
    return token_for_session(resources.secret, kind, token)


async def sign_out(
    request: Request,
    response: Response,
    db: AsyncSession,
    resources: Resources,
    kind: SessionKind,
    ip_address: str | None,
) -> None:
    token = request.cookies.get(SESSION_COOKIES[kind])
    if token:
        user_id = await revoke_session(db, token, kind)
        if user_id and kind is SessionKind.ADMIN:
            record_event(db, "admin.logout", actor_user_id=user_id, ip_address=ip_address)
        await db.commit()
    clear_session_cookie(response, kind, resources.settings.cookie_secure)
