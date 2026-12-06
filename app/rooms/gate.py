from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import GameSettings
from app.questions.game_settings import ROW_ID

GATE_LOCK = 7_301_002


def under_maintenance() -> AppError:
    return AppError("maintenance", "New games are paused for maintenance.", 409)


async def ensure_accepting_games(db: AsyncSession) -> None:
    await db.execute(select(func.pg_advisory_xact_lock_shared(GATE_LOCK)))
    switch = select(GameSettings.maintenance).where(GameSettings.id == ROW_ID)
    if (await db.execute(switch)).scalar_one_or_none():
        raise under_maintenance()


async def hold_gate(db: AsyncSession) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(GATE_LOCK)))
