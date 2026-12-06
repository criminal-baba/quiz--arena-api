from collections.abc import AsyncIterator
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.sessions import AuthContext, resolve_session
from app.core.cookies import SESSION_COOKIES
from app.core.errors import unauthorized
from app.core.network import client_ip
from app.core.resources import Resources
from app.models import SessionKind


def get_resources(request: Request) -> Resources:
    return cast(Resources, request.app.state.resources)


ResourcesDep = Annotated[Resources, Depends(get_resources)]


async def get_db(resources: ResourcesDep) -> AsyncIterator[AsyncSession]:
    async with resources.session_factory() as session:
        yield session


DbDep = Annotated[AsyncSession, Depends(get_db)]


def get_client_ip(request: Request, resources: ResourcesDep) -> str | None:
    return client_ip(request, resources.settings.client_ip_header)


ClientIpDep = Annotated[str | None, Depends(get_client_ip)]


async def limit_auth_requests(resources: ResourcesDep, ip_address: ClientIpDep) -> None:
    await resources.limiter.hit(
        "auth_ip",
        ip_address or "unknown",
        resources.settings.auth_requests_per_minute_per_ip,
        60,
    )


async def _require_session(
    request: Request, db: AsyncSession, resources: Resources, kind: SessionKind
) -> AuthContext:
    token = request.cookies.get(SESSION_COOKIES[kind])
    context = await resolve_session(db, token, kind, resources.settings) if token else None
    if context is None:
        raise unauthorized()
    return context


async def require_player(request: Request, db: DbDep, resources: ResourcesDep) -> AuthContext:
    return await _require_session(request, db, resources, SessionKind.PLAYER)


async def require_admin(request: Request, db: DbDep, resources: ResourcesDep) -> AuthContext:
    return await _require_session(request, db, resources, SessionKind.ADMIN)


PlayerDep = Annotated[AuthContext, Depends(require_player)]
AdminDep = Annotated[AuthContext, Depends(require_admin)]
