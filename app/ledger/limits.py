import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.access import has_permission, lock_actor, not_allowed
from app.core.config import Settings
from app.core.errors import AppError
from app.models import CoinEntry, CoinEntryKind, Permission, UserRole


async def check_adjuster(
    db: AsyncSession, settings: Settings, actor_id: uuid.UUID, amount: int
) -> None:
    actor = await lock_actor(db, actor_id)
    if not await has_permission(db, actor, Permission.ADJUST_COINS):
        raise not_allowed()
    if actor.role != UserRole.MODERATOR:
        return
    query = select(func.coalesce(func.sum(func.abs(CoinEntry.amount)), 0)).where(
        CoinEntry.created_by == actor.id,
        CoinEntry.kind == CoinEntryKind.ADMIN_ADJUSTMENT,
        CoinEntry.created_at > datetime.now(UTC) - timedelta(days=1),
    )
    used = int((await db.execute(query)).scalar_one())
    if used + abs(amount) > settings.moderator_daily_coin_limit:
        raise AppError(
            "daily_coin_limit",
            f"A moderator can move {settings.moderator_daily_coin_limit} coins a day.",
            409,
        )
