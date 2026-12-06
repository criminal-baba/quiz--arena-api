import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import hash_token, new_token
from app.models import STAFF_ROLES, SessionKind, User, UserRole, UserSession

TOUCH_INTERVAL = timedelta(seconds=60)
REVOKED_RETENTION = timedelta(days=7)


@dataclass
class AuthContext:
    user: User
    session: UserSession


def roles_for(kind: SessionKind) -> tuple[UserRole, ...]:
    if kind is SessionKind.ADMIN:
        return STAFF_ROLES
    return (UserRole.PLAYER,)


def lifetime_seconds(settings: Settings, kind: SessionKind) -> int:
    if kind is SessionKind.ADMIN:
        return settings.admin_session_ttl_seconds
    return settings.player_session_ttl_seconds


def idle_seconds(settings: Settings, kind: SessionKind) -> int:
    if kind is SessionKind.ADMIN:
        return settings.admin_session_idle_seconds
    return settings.player_session_idle_seconds


def create_session(
    db: AsyncSession,
    user: User,
    kind: SessionKind,
    settings: Settings,
    ip_address: str | None,
    user_agent: str | None,
) -> str:
    token = new_token()
    now = datetime.now(UTC)
    db.add(
        UserSession(
            user_id=user.id,
            kind=kind,
            token_hash=hash_token(token),
            ip_address=ip_address,
            user_agent=user_agent[:300] if user_agent else None,
            last_seen_at=now,
            expires_at=now + timedelta(seconds=lifetime_seconds(settings, kind)),
        )
    )
    return token


async def resolve_session(
    db: AsyncSession, token: str, kind: SessionKind, settings: Settings
) -> AuthContext | None:
    now = datetime.now(UTC)
    query = (
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(
            UserSession.token_hash == hash_token(token),
            UserSession.kind == kind,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
            UserSession.last_seen_at > now - timedelta(seconds=idle_seconds(settings, kind)),
            User.is_active.is_(True),
            User.role.in_(roles_for(kind)),
        )
    )
    if kind is SessionKind.ADMIN:
        query = query.where(User.totp_enabled_at.is_not(None))
    row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    session, user = row
    if now - session.last_seen_at > TOUCH_INTERVAL:
        await mark_active(db, user.id, now)
        session.last_seen_at = now
        await db.commit()
    return AuthContext(user=user, session=session)


async def mark_active(db: AsyncSession, user_id: uuid.UUID, when: datetime) -> None:
    await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(last_active_at=when, updated_at=User.updated_at)
        .execution_options(synchronize_session=False)
    )


async def revoke_session(db: AsyncSession, token: str, kind: SessionKind) -> uuid.UUID | None:
    result = await db.execute(
        update(UserSession)
        .where(
            UserSession.token_hash == hash_token(token),
            UserSession.kind == kind,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
        .returning(UserSession.user_id)
    )
    return result.scalar_one_or_none()


async def revoke_user_sessions(
    db: AsyncSession, user_id: uuid.UUID, keep: uuid.UUID | None = None
) -> None:
    conditions = [UserSession.user_id == user_id, UserSession.revoked_at.is_(None)]
    if keep is not None:
        conditions.append(UserSession.id != keep)
    await db.execute(update(UserSession).where(*conditions).values(revoked_at=datetime.now(UTC)))


async def delete_expired_sessions(db: AsyncSession) -> int:
    now = datetime.now(UTC)
    result = await db.execute(
        delete(UserSession).where(
            or_(
                UserSession.expires_at < now,
                UserSession.revoked_at < now - REVOKED_RETENTION,
            )
        )
    )
    return cast(CursorResult[Any], result).rowcount
