import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import ColumnElement, select

from app.core.resources import Resources
from app.game.events import publish_quietly
from app.game.state import heartbeat_key
from app.models import Round, RoundStatus
from app.rooms import service

log = structlog.get_logger()
StillStale = Callable[[Round], Awaitable[bool]]


async def cancel_round(
    resources: Resources,
    round_id: uuid.UUID,
    reason: str,
    still_stale: StillStale | None = None,
) -> bool:
    async with resources.session_factory() as db:
        room = await service.lock_round(db, round_id)
        if still_stale is not None and not await still_stale(room):
            return False
        events = await service.cancel_locked_round(db, resources.settings, room, reason)
        await db.commit()
    await publish_quietly(resources.redis, events)
    if events:
        log.warning("room_cancelled", round_id=str(round_id), reason=reason)
    return bool(events)


async def _candidates(resources: Resources, *conditions: ColumnElement[bool]) -> list[uuid.UUID]:
    async with resources.session_factory() as db:
        return list((await db.execute(select(Round.id).where(*conditions))).scalars())


async def sweep_rooms(resources: Resources) -> int:
    settings = resources.settings
    now = datetime.now(UTC)
    ready_cutoff = now - timedelta(seconds=settings.ready_room_timeout_seconds)
    running_cutoff = now - timedelta(seconds=settings.runner_heartbeat_ttl_seconds)

    async def unfilled(room: Round) -> bool:
        return (
            room.status == RoundStatus.OPEN
            and room.expires_at is not None
            and room.expires_at <= now
        )

    async def never_started(room: Round) -> bool:
        return (
            room.status == RoundStatus.READY
            and room.filled_at is not None
            and room.filled_at <= ready_cutoff
        )

    async def abandoned(room: Round) -> bool:
        return room.status == RoundStatus.RUNNING and not await resources.redis.exists(
            heartbeat_key(room.id)
        )

    checks: list[tuple[str, StillStale, tuple[ColumnElement[bool], ...]]] = [
        ("not_filled", unfilled, (Round.status == RoundStatus.OPEN, Round.expires_at <= now)),
        (
            "game_not_started",
            never_started,
            (Round.status == RoundStatus.READY, Round.filled_at <= ready_cutoff),
        ),
        (
            "game_interrupted",
            abandoned,
            (Round.status == RoundStatus.RUNNING, Round.started_at <= running_cutoff),
        ),
    ]
    cancelled = 0
    for reason, still_stale, conditions in checks:
        for round_id in await _candidates(resources, *conditions):
            cancelled += await cancel_round(resources, round_id, reason, still_stale)

    async with resources.session_factory() as db:
        await service.ensure_open_rooms(db, settings)
        await db.commit()
    return cancelled
