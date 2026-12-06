import uuid

from fastapi import APIRouter, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import staff
from app.admin.access import permissions_of
from app.core.deps import AdminDep, ClientIpDep, DbDep, ResourcesDep
from app.models import Permission, User, UserRole
from app.schemas.staff import StaffIn, StaffOut, StaffResetIn, StaffUpdateIn

admin_router = APIRouter(prefix="/staff")


async def staff_out(db: AsyncSession, user: User) -> StaffOut:
    return StaffOut(
        id=user.id,
        username=user.username or "",
        display_name=user.display_name,
        role=user.role,
        is_active=user.is_active,
        two_factor_set_up=user.totp_enabled_at is not None,
        must_change_password=user.must_change_password,
        permissions=await permissions_of(db, user),
        created_at=user.created_at,
    )


async def saved(db: AsyncSession, user: User) -> StaffOut:
    await db.commit()
    await db.refresh(user)
    return await staff_out(db, user)


@admin_router.get("", response_model=list[StaffOut])
async def list_staff(context: AdminDep, db: DbDep) -> list[StaffOut]:
    return [await staff_out(db, user) for user in await staff.list_staff(db, context.user)]


@admin_router.post("", response_model=StaffOut, status_code=status.HTTP_201_CREATED)
async def add_staff(
    data: StaffIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> StaffOut:
    user = await staff.create_staff(
        db,
        resources.passwords,
        context.user,
        username=data.username,
        display_name=data.display_name,
        password=data.password,
        role=UserRole(data.role),
        ip_address=ip_address,
    )
    return await saved(db, user)


@admin_router.patch("/{staff_id}", response_model=StaffOut)
async def edit_staff(
    staff_id: uuid.UUID,
    data: StaffUpdateIn,
    context: AdminDep,
    db: DbDep,
    ip_address: ClientIpDep,
) -> StaffOut:
    user = await staff.set_active(db, context.user.id, staff_id, data.is_active, ip_address)
    return await saved(db, user)


@admin_router.post("/{staff_id}/reset", response_model=StaffOut)
async def reset_staff(
    staff_id: uuid.UUID,
    data: StaffResetIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> StaffOut:
    user = await staff.reset_staff(
        db, resources.passwords, context.user.id, staff_id, data.password, ip_address
    )
    return await saved(db, user)


@admin_router.put("/{staff_id}/permissions/{permission}", response_model=StaffOut)
async def grant(
    staff_id: uuid.UUID,
    permission: Permission,
    context: AdminDep,
    db: DbDep,
    ip_address: ClientIpDep,
) -> StaffOut:
    user = await staff.grant_permission(db, context.user.id, staff_id, permission, ip_address)
    return await saved(db, user)


@admin_router.delete("/{staff_id}/permissions/{permission}", response_model=StaffOut)
async def revoke(
    staff_id: uuid.UUID,
    permission: Permission,
    context: AdminDep,
    db: DbDep,
    ip_address: ClientIpDep,
) -> StaffOut:
    user = await staff.revoke_permission(db, context.user.id, staff_id, permission, ip_address)
    return await saved(db, user)
