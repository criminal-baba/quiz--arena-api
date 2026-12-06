import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import AdminDep, DbDep
from app.core.errors import AppError
from app.models import Permission, StaffPermission, User, UserRole

ADMINS = (UserRole.SUPER_ADMIN, UserRole.ADMIN)
Guard = Callable[..., Awaitable[None]]


def not_allowed() -> AppError:
    return AppError("not_allowed", "Your role cannot do this.", 403)


async def require_password_changed(context: AdminDep) -> None:
    if context.user.must_change_password:
        raise AppError("password_change_required", "Change your password first.", 403)


def allow_roles(*roles: UserRole) -> Guard:
    async def guard(context: AdminDep) -> None:
        if context.user.role not in roles:
            raise not_allowed()

    return guard


only_admins = allow_roles(*ADMINS)
only_super_admin = allow_roles(UserRole.SUPER_ADMIN)


async def permissions_of(db: AsyncSession, user: User) -> list[Permission]:
    if user.role == UserRole.SUPER_ADMIN:
        return list(Permission)
    query = select(StaffPermission.permission).where(StaffPermission.user_id == user.id)
    held = set((await db.execute(query)).scalars())
    return [permission for permission in Permission if permission in held]


async def has_permission(db: AsyncSession, user: User, permission: Permission) -> bool:
    return permission in await permissions_of(db, user)


def allow_permission(permission: Permission) -> Guard:
    async def guard(context: AdminDep, db: DbDep) -> None:
        if not await has_permission(db, context.user, permission):
            raise not_allowed()

    return guard


async def lock_actor(db: AsyncSession, user_id: uuid.UUID) -> User:
    query = (
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    actor = (await db.execute(query)).scalar_one()
    if not actor.is_active:
        raise not_allowed()
    return actor
