from typing import Any

import structlog

from app.auth.sessions import delete_expired_sessions
from app.core.idempotency import delete_old_keys
from app.rooms.sweeper import sweep_rooms

log = structlog.get_logger()


async def purge_expired_sessions(ctx: dict[Any, Any], *_: Any, **__: Any) -> int:
    async with ctx["session_factory"]() as db:
        removed = await delete_expired_sessions(db)
        await db.commit()
    log.info("expired_sessions_purged", removed=removed)
    return removed


async def purge_old_idempotency_keys(ctx: dict[Any, Any], *_: Any, **__: Any) -> int:
    async with ctx["session_factory"]() as db:
        removed = await delete_old_keys(db)
        await db.commit()
    return removed


async def sweep_stale_rooms(ctx: dict[Any, Any], *_: Any, **__: Any) -> int:
    return await sweep_rooms(ctx["resources"])
