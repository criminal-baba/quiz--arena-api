import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.models import GameSettings
from app.schemas.stock import GameSettingsUpdate

ROW_ID = 1


async def load(db: AsyncSession) -> GameSettings:
    row = await db.get(GameSettings, ROW_ID)
    if row is None:
        await db.execute(insert(GameSettings).values(id=ROW_ID).on_conflict_do_nothing())
        row = await db.get_one(GameSettings, ROW_ID)
    return row


async def update(
    db: AsyncSession, data: GameSettingsUpdate, admin_id: uuid.UUID, ip_address: str | None
) -> GameSettings:
    row = await load(db)
    changes = data.model_dump(exclude_none=True)
    before = {name: getattr(row, name) for name in changes}
    for name, value in changes.items():
        setattr(row, name, value)
    row.updated_by = admin_id
    record_event(
        db,
        "settings.updated",
        actor_user_id=admin_id,
        target_type="settings",
        ip_address=ip_address,
        details={"before": before, "after": changes},
    )
    await db.flush()
    await db.refresh(row)
    return row
