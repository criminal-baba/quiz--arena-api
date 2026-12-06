import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.auth.sessions import revoke_user_sessions
from app.core.config import Settings
from app.core.errors import AppError
from app.game.events import RoomEvent
from app.models import (
    CoinEntry,
    CoinEntryKind,
    Result,
    Round,
    RoundStatus,
    User,
    UserRole,
)
from app.rooms import service as rooms

Sort = Literal["joined", "last_active"]
ENTRY_KINDS = (CoinEntryKind.ENTRY_CHARGE, CoinEntryKind.ENTRY_REFUND)
RECENT = 20


@dataclass(frozen=True)
class Stats:
    games_played: int = 0
    wins: int = 0
    play_seconds: int = 0
    coins_spent: int = 0
    coin_balance: int = 0


def real_players() -> list[ColumnElement[bool]]:
    return [User.role == UserRole.PLAYER, ~User.is_bot]


def player_not_found() -> AppError:
    return AppError("player_not_found", "That player does not exist.", 404)


async def find_player(db: AsyncSession, player_id: uuid.UUID, *, lock: bool = False) -> User:
    query = select(User).where(User.id == player_id, *real_players())
    if lock:
        query = query.with_for_update(key_share=True).execution_options(populate_existing=True)
    player = (await db.execute(query)).scalar_one_or_none()
    if player is None:
        raise player_not_found()
    return player


async def list_players(
    db: AsyncSession,
    *,
    search: str | None,
    is_active: bool | None,
    sort: Sort,
    limit: int,
    offset: int,
) -> tuple[list[User], int]:
    conditions = real_players()
    if search:
        name = func.lower(User.display_name)
        conditions.append(name.contains(search.lower(), autoescape=True))
    if is_active is not None:
        conditions.append(User.is_active.is_(is_active))
    total = (
        await db.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    newest = (
        User.last_active_at.desc().nulls_last() if sort == "last_active" else User.created_at.desc()
    )
    rows = await db.execute(
        select(User).where(*conditions).order_by(newest, User.id).limit(limit).offset(offset)
    )
    return list(rows.scalars()), total


async def stats_for(db: AsyncSession, player_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Stats]:
    if not player_ids:
        return {}
    duration = func.extract("epoch", Round.finished_at - Round.started_at)
    games = {
        user_id: (played, wins, int(seconds))
        for user_id, played, wins, seconds in await db.execute(
            select(
                Result.user_id,
                func.count(),
                func.count().filter(Result.is_winner),
                func.coalesce(func.sum(duration), 0),
            )
            .join(Round, Round.id == Result.round_id)
            .where(Result.user_id.in_(player_ids), Round.status == RoundStatus.FINISHED)
            .group_by(Result.user_id)
        )
    }
    coins = {
        user_id: (int(spent), int(balance))
        for user_id, spent, balance in await db.execute(
            select(
                CoinEntry.user_id,
                func.coalesce(
                    func.sum(-CoinEntry.amount).filter(CoinEntry.kind.in_(ENTRY_KINDS)), 0
                ),
                func.sum(CoinEntry.amount),
            )
            .where(CoinEntry.user_id.in_(player_ids))
            .group_by(CoinEntry.user_id)
        )
    }
    found: dict[uuid.UUID, Stats] = {}
    for player_id in player_ids:
        played, wins, seconds = games.get(player_id, (0, 0, 0))
        spent, balance = coins.get(player_id, (0, 0))
        found[player_id] = Stats(played, wins, seconds, spent, balance)
    return found


async def summary(db: AsyncSession) -> dict[str, int]:
    now = datetime.now(UTC)
    day, week = now - timedelta(days=1), now - timedelta(days=7)
    count = func.count()
    row = (
        await db.execute(
            select(
                count.label("total"),
                count.filter(~User.is_active).label("deactivated"),
                count.filter(User.created_at > day).label("joined_last_day"),
                count.filter(User.created_at > week).label("joined_last_7_days"),
                count.filter(User.last_active_at > day).label("active_last_day"),
                count.filter(User.last_active_at > week).label("active_last_7_days"),
            ).where(*real_players())
        )
    ).one()
    return {name: int(value) for name, value in row._mapping.items()}


async def recent_games(db: AsyncSession, player_id: uuid.UUID) -> list[tuple[Result, Round]]:
    rows = await db.execute(
        select(Result, Round)
        .join(Round, Round.id == Result.round_id)
        .where(Result.user_id == player_id)
        .order_by(Result.created_at.desc(), Result.id)
        .limit(RECENT)
    )
    return [(result, room) for result, room in rows]


async def _leave_waiting_room(
    db: AsyncSession, settings: Settings, player_id: uuid.UUID
) -> list[RoomEvent]:
    current = await rooms.active_room_of(db, player_id)
    if current is None:
        return []
    room = await rooms.lock_round(db, current.id)
    seat = await rooms.seat_of(db, room.id, player_id)
    if room.status != RoundStatus.OPEN or seat is None:
        return []
    if room.is_private and room.created_by == player_id:
        return await rooms.cancel_locked_round(db, settings, room, "host_left")
    return await rooms.release_seat(db, room, seat)


async def set_active(
    db: AsyncSession,
    settings: Settings,
    actor_id: uuid.UUID,
    player_id: uuid.UUID,
    *,
    is_active: bool,
    reason: str,
    ip_address: str | None,
) -> tuple[User, list[RoomEvent]]:
    player = await find_player(db, player_id, lock=True)
    if player.is_active == is_active:
        return player, []
    player.is_active = is_active
    events: list[RoomEvent] = []
    if not is_active:
        await db.flush()
        events = await _leave_waiting_room(db, settings, player.id)
        await revoke_user_sessions(db, player.id)
    record_event(
        db,
        "player.activated" if is_active else "player.deactivated",
        actor_user_id=actor_id,
        target_type="user",
        target_id=str(player.id),
        ip_address=ip_address,
        details={"reason": reason} if reason else None,
    )
    return player, events
