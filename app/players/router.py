import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.access import ADMINS, allow_permission, only_admins
from app.auth.service import require_phone
from app.core.deps import AdminDep, ClientIpDep, DbDep, ResourcesDep
from app.core.idempotency import Applied, IdempotencyKeyHeader, run_once
from app.game.events import publish_quietly
from app.ledger import service as ledger
from app.ledger.limits import check_adjuster
from app.models import Permission, User
from app.players import service
from app.schemas.coins import CoinAdjustOut, CoinChangeIn, CoinEntryOut
from app.schemas.players import (
    PlayerDetailOut,
    PlayerGameOut,
    PlayerLookupIn,
    PlayerOut,
    PlayerPage,
    PlayerStatusIn,
    PlayerSummaryOut,
)

admin_router = APIRouter(prefix="/players")


def player_out(player: User, stats: service.Stats, viewer: User) -> PlayerOut:
    contacts = viewer.role in ADMINS
    return PlayerOut(
        id=player.id,
        display_name=player.display_name,
        phone=player.phone if contacts else None,
        email=player.email if contacts else None,
        is_active=player.is_active,
        joined_at=player.created_at,
        last_active_at=player.last_active_at,
        games_played=stats.games_played,
        wins=stats.wins,
        losses=stats.games_played - stats.wins,
        play_seconds=stats.play_seconds,
        coins_spent=stats.coins_spent,
        coin_balance=stats.coin_balance,
    )


async def detail(db: AsyncSession, player: User, viewer: User) -> PlayerDetailOut:
    stats = (await service.stats_for(db, [player.id]))[player.id]
    entries = None
    if viewer.role in ADMINS:
        entries = [
            CoinEntryOut.model_validate(entry).model_copy(update={"room_size": size})
            for entry, size in await ledger.entries_for(db, player.id, service.RECENT, None)
        ]
    return PlayerDetailOut(
        **player_out(player, stats, viewer).model_dump(),
        recent_games=[
            PlayerGameOut(
                room_id=room.id,
                size=room.size,
                is_private=room.is_private,
                finished_at=room.finished_at,
                rank=result.rank,
                score=result.score,
                correct_count=result.correct_count,
                is_winner=result.is_winner,
            )
            for result, room in await service.recent_games(db, player.id)
        ],
        coin_entries=entries,
    )


@admin_router.get("", response_model=PlayerPage)
async def list_players(
    context: AdminDep,
    db: DbDep,
    search: Annotated[str | None, Query(min_length=2, max_length=50)] = None,
    state: Annotated[Literal["active", "deactivated"] | None, Query(alias="status")] = None,
    sort: service.Sort = "joined",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PlayerPage:
    players, total = await service.list_players(
        db,
        search=search,
        is_active=None if state is None else state == "active",
        sort=sort,
        limit=limit,
        offset=offset,
    )
    stats = await service.stats_for(db, [player.id for player in players])
    return PlayerPage(
        items=[player_out(player, stats[player.id], context.user) for player in players],
        total=total,
    )


@admin_router.get("/summary", response_model=PlayerSummaryOut)
async def player_summary(db: DbDep) -> PlayerSummaryOut:
    return PlayerSummaryOut(**await service.summary(db))


@admin_router.post("/lookup", response_model=PlayerDetailOut, dependencies=[Depends(only_admins)])
async def find_by_phone(
    data: PlayerLookupIn, context: AdminDep, db: DbDep, resources: ResourcesDep
) -> PlayerDetailOut:
    phone = require_phone(resources, data.phone)
    player = await service.find_player(db, await ledger.player_id_by_phone(db, phone))
    return await detail(db, player, context.user)


@admin_router.get("/{player_id}", response_model=PlayerDetailOut)
async def read_player(player_id: uuid.UUID, context: AdminDep, db: DbDep) -> PlayerDetailOut:
    return await detail(db, await service.find_player(db, player_id), context.user)


@admin_router.patch(
    "/{player_id}", response_model=PlayerDetailOut, dependencies=[Depends(only_admins)]
)
async def set_player_status(
    player_id: uuid.UUID,
    data: PlayerStatusIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> PlayerDetailOut:
    viewer = context.user
    player, events = await service.set_active(
        db,
        resources.settings,
        viewer.id,
        player_id,
        is_active=data.is_active,
        reason=data.reason,
        ip_address=ip_address,
    )
    await db.commit()
    await publish_quietly(resources.redis, events)
    return await detail(db, player, viewer)


@admin_router.post(
    "/{player_id}/coins",
    response_model=CoinAdjustOut,
    dependencies=[Depends(allow_permission(Permission.ADJUST_COINS))],
)
async def adjust_player_coins(
    player_id: uuid.UUID,
    data: CoinChangeIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
    idempotency_key: IdempotencyKeyHeader,
) -> CoinAdjustOut:
    admin_id = context.user.id

    async def action() -> Applied:
        await check_adjuster(db, resources.settings, admin_id, data.amount)
        await service.find_player(db, player_id)
        balance = await ledger.adjust_balance(
            db,
            admin_id=admin_id,
            user_id=player_id,
            amount=data.amount,
            note=data.note,
            ip_address=ip_address,
        )
        return Applied(CoinAdjustOut(user_id=player_id, balance=balance).model_dump(mode="json"))

    scope = f"players.coins:{player_id}"
    applied = await run_once(db, admin_id, idempotency_key, scope, data.model_dump(), action)
    return CoinAdjustOut.model_validate(applied.body)
