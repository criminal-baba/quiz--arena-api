import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.resources import Resources
from app.models import GameSettings, Round, RoundStatus
from app.questions import game_settings
from app.rooms import gate
from app.rooms.sweeper import cancel_round
from app.schemas.operations import MaintenanceIn, MaintenanceNoticeOut, MaintenanceOut


async def notice(db: AsyncSession) -> MaintenanceNoticeOut:
    row = await db.get(GameSettings, game_settings.ROW_ID, populate_existing=True)
    if row is None or not row.maintenance:
        return MaintenanceNoticeOut(on=False, message_en=None, message_bn=None)
    return MaintenanceNoticeOut(
        on=True, message_en=row.maintenance_en, message_bn=row.maintenance_bn
    )


async def status(db: AsyncSession) -> MaintenanceOut:
    waiting = func.coalesce(func.sum(Round.seats_taken).filter(Round.status == RoundStatus.OPEN), 0)
    running, ready, seated = (
        await db.execute(
            select(
                func.count().filter(Round.status == RoundStatus.RUNNING),
                func.count().filter(Round.status == RoundStatus.READY),
                waiting,
            ).where(Round.status.in_((RoundStatus.OPEN, RoundStatus.READY, RoundStatus.RUNNING)))
        )
    ).one()
    return MaintenanceOut(
        **(await notice(db)).model_dump(),
        running_games=running,
        ready_games=ready,
        waiting_players=int(seated),
    )


async def switch(
    db: AsyncSession, data: MaintenanceIn, admin_id: uuid.UUID, ip_address: str | None
) -> None:
    await gate.hold_gate(db)
    row = await game_settings.load(db)
    row.maintenance = data.on
    row.maintenance_en = (data.message_en or None) if data.on else None
    row.maintenance_bn = (data.message_bn or None) if data.on else None
    row.updated_by = admin_id
    record_event(
        db,
        "maintenance.on" if data.on else "maintenance.off",
        actor_user_id=admin_id,
        target_type="settings",
        ip_address=ip_address,
        details={"message_en": row.maintenance_en} if row.maintenance_en else None,
    )
    await db.flush()


async def close_waiting_rooms(resources: Resources) -> int:
    waiting = (Round.status == RoundStatus.OPEN, Round.seats_taken > 0)
    async with resources.session_factory() as db:
        room_ids = list((await db.execute(select(Round.id).where(*waiting))).scalars())

    async def still_waiting(room: Round) -> bool:
        return room.status == RoundStatus.OPEN and room.seats_taken > 0

    closed = 0
    for room_id in room_ids:
        closed += await cancel_round(resources, room_id, "maintenance", still_waiting)
    return closed
