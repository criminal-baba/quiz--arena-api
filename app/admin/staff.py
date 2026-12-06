import uuid

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import service
from app.admin.access import lock_actor, not_allowed, permissions_of
from app.admin.audit import record_event
from app.auth.sessions import revoke_user_sessions
from app.core.errors import AppError
from app.core.security import PasswordService
from app.models import STAFF_ROLES, Permission, StaffPermission, User, UserRole

MANAGED_ROLES: dict[str, tuple[UserRole, ...]] = {
    UserRole.SUPER_ADMIN: (UserRole.ADMIN, UserRole.MODERATOR),
    UserRole.ADMIN: (UserRole.MODERATOR,),
    UserRole.MODERATOR: (),
}


def can_manage(actor: User, role: str) -> bool:
    return role in MANAGED_ROLES.get(actor.role, ())


async def list_staff(db: AsyncSession, actor: User) -> list[User]:
    query = select(User).where(User.role.in_(STAFF_ROLES))
    if actor.role != UserRole.SUPER_ADMIN:
        query = query.where(or_(User.role == UserRole.MODERATOR, User.id == actor.id))
    return list((await db.execute(query.order_by(User.username))).scalars())


async def find_managed(db: AsyncSession, actor: User, staff_id: uuid.UUID) -> User:
    query = (
        select(User)
        .where(User.id == staff_id, User.role.in_(STAFF_ROLES))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    target = (await db.execute(query)).scalar_one_or_none()
    if target is None:
        raise AppError("not_found", "That staff account does not exist.", 404)
    if target.id == actor.id or not can_manage(actor, target.role):
        raise not_allowed()
    return target


async def create_staff(
    db: AsyncSession,
    passwords: PasswordService,
    actor: User,
    *,
    username: str,
    display_name: str,
    password: str,
    role: UserRole,
    ip_address: str | None,
) -> User:
    if not can_manage(actor, role):
        raise not_allowed()
    user = await service.add_staff_account(
        db,
        passwords,
        username=username,
        display_name=display_name,
        password=password,
        role=role,
        must_change_password=True,
    )
    record_event(
        db,
        "staff.created",
        actor_user_id=actor.id,
        target_type="user",
        target_id=str(user.id),
        ip_address=ip_address,
        details={"role": role},
    )
    return user


async def set_active(
    db: AsyncSession,
    actor_id: uuid.UUID,
    staff_id: uuid.UUID,
    is_active: bool,
    ip_address: str | None,
) -> User:
    actor = await lock_actor(db, actor_id)
    target = await find_managed(db, actor, staff_id)
    target.is_active = is_active
    if not is_active:
        for permission in Permission:
            await _remove_permission(db, target.id, permission)
        await revoke_user_sessions(db, target.id)
    record_event(
        db,
        "staff.activated" if is_active else "staff.deactivated",
        actor_user_id=actor.id,
        target_type="user",
        target_id=str(target.id),
        ip_address=ip_address,
    )
    return target


async def reset_staff(
    db: AsyncSession,
    passwords: PasswordService,
    actor_id: uuid.UUID,
    staff_id: uuid.UUID,
    password: str,
    ip_address: str | None,
) -> User:
    actor = await lock_actor(db, actor_id)
    target = await find_managed(db, actor, staff_id)
    await service.replace_credentials(db, passwords, target, password)
    target.must_change_password = True
    record_event(
        db,
        "staff.reset",
        actor_user_id=actor.id,
        target_type="user",
        target_id=str(target.id),
        ip_address=ip_address,
    )
    return target


async def change_own_password(
    db: AsyncSession,
    passwords: PasswordService,
    user: User,
    current_password: str,
    new_password: str,
    keep_session_id: uuid.UUID,
    ip_address: str | None,
) -> None:
    if not await passwords.verify(user.password_hash, current_password):
        raise AppError("wrong_password", "The current password is not correct.", 403)
    service.check_admin_password(new_password)
    if current_password == new_password:
        raise AppError("weak_password", "Choose a password you have not just used.")
    user.password_hash = await passwords.hash(new_password)
    user.must_change_password = False
    await revoke_user_sessions(db, user.id, keep=keep_session_id)
    record_event(db, "staff.password_changed", actor_user_id=user.id, ip_address=ip_address)


async def grant_permission(
    db: AsyncSession,
    actor_id: uuid.UUID,
    staff_id: uuid.UUID,
    permission: Permission,
    ip_address: str | None,
) -> User:
    actor = await lock_actor(db, actor_id)
    target = await find_managed(db, actor, staff_id)
    if permission not in await permissions_of(db, actor):
        raise not_allowed()
    if not target.is_active:
        raise AppError("staff_inactive", "Activate this account first.", 409)
    held = await db.get(StaffPermission, (target.id, permission))
    if held is None:
        db.add(StaffPermission(user_id=target.id, permission=permission, granted_by=actor.id))
    elif actor.role == UserRole.SUPER_ADMIN:
        held.granted_by = actor.id
    record_event(
        db,
        "permission.granted",
        actor_user_id=actor.id,
        target_type="user",
        target_id=str(target.id),
        ip_address=ip_address,
        details={"permission": permission},
    )
    await db.flush()
    return target


async def revoke_permission(
    db: AsyncSession,
    actor_id: uuid.UUID,
    staff_id: uuid.UUID,
    permission: Permission,
    ip_address: str | None,
) -> User:
    actor = await lock_actor(db, actor_id)
    target = await find_managed(db, actor, staff_id)
    held = await db.get(StaffPermission, (target.id, permission))
    if held is None:
        return target
    if actor.role != UserRole.SUPER_ADMIN and held.granted_by != actor.id:
        raise not_allowed()
    also_removed = await _remove_permission(db, target.id, permission)
    record_event(
        db,
        "permission.revoked",
        actor_user_id=actor.id,
        target_type="user",
        target_id=str(target.id),
        ip_address=ip_address,
        details={"permission": permission, "also_removed_from": also_removed},
    )
    return target


async def _remove_permission(
    db: AsyncSession, user_id: uuid.UUID, permission: Permission
) -> list[str]:
    passed_on = await db.execute(
        delete(StaffPermission)
        .where(StaffPermission.granted_by == user_id, StaffPermission.permission == permission)
        .returning(StaffPermission.user_id)
    )
    removed = [str(item) for item in passed_on.scalars()]
    await db.execute(
        delete(StaffPermission).where(
            StaffPermission.user_id == user_id, StaffPermission.permission == permission
        )
    )
    return removed
