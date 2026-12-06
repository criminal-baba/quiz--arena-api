import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.admin.access import only_super_admin
from app.core.deps import AdminDep, ClientIpDep, DbDep, ResourcesDep
from app.models.notice import AnnouncementState
from app.operations import announcements, maintenance
from app.schemas.operations import (
    AnnouncementIn,
    AnnouncementOut,
    AnnouncementPage,
    AnnouncementUpdate,
    MaintenanceChangeOut,
    MaintenanceIn,
    MaintenanceOut,
    NoticeOut,
    NoticesOut,
)

router = APIRouter(tags=["notices"])
admin_router = APIRouter()


@router.get("/notices", response_model=NoticesOut)
async def notices(db: DbDep) -> NoticesOut:
    return NoticesOut(
        maintenance=await maintenance.notice(db),
        announcements=[NoticeOut.model_validate(item) for item in await announcements.current(db)],
    )


@admin_router.get("/maintenance", response_model=MaintenanceOut)
async def read_maintenance(db: DbDep) -> MaintenanceOut:
    return await maintenance.status(db)


@admin_router.put(
    "/maintenance",
    response_model=MaintenanceChangeOut,
    dependencies=[Depends(only_super_admin)],
)
async def set_maintenance(
    data: MaintenanceIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> MaintenanceChangeOut:
    await maintenance.switch(db, data, context.user.id, ip_address)
    await db.commit()
    closed = await maintenance.close_waiting_rooms(resources) if data.on else 0
    current = await maintenance.status(db)
    return MaintenanceChangeOut(**current.model_dump(), cancelled_rooms=closed)


@admin_router.get("/announcements", response_model=AnnouncementPage)
async def list_announcements(
    db: DbDep,
    state: Annotated[AnnouncementState | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AnnouncementPage:
    rows, total = await announcements.list_all(db, state, limit, offset)
    return AnnouncementPage(
        items=[AnnouncementOut.model_validate(item) for item in rows], total=total
    )


@admin_router.post(
    "/announcements", response_model=AnnouncementOut, status_code=status.HTTP_201_CREATED
)
async def add_announcement(
    data: AnnouncementIn, context: AdminDep, db: DbDep, ip_address: ClientIpDep
) -> AnnouncementOut:
    item = await announcements.create(db, data, context.user.id, ip_address)
    await db.commit()
    return AnnouncementOut.model_validate(item)


@admin_router.patch("/announcements/{announcement_id}", response_model=AnnouncementOut)
async def edit_announcement(
    announcement_id: uuid.UUID,
    data: AnnouncementUpdate,
    context: AdminDep,
    db: DbDep,
    ip_address: ClientIpDep,
) -> AnnouncementOut:
    item = await announcements.update(db, announcement_id, data, context.user.id, ip_address)
    await db.commit()
    return AnnouncementOut.model_validate(item)


@admin_router.delete("/announcements/{announcement_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_announcement(
    announcement_id: uuid.UUID, context: AdminDep, db: DbDep, ip_address: ClientIpDep
) -> None:
    await announcements.remove(db, announcement_id, context.user.id, ip_address)
    await db.commit()
