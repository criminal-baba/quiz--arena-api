import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.deps import AdminDep, ClientIpDep, DbDep, PlayerDep, ResourcesDep
from app.core.errors import AppError
from app.core.idempotency import Applied, IdempotencyKeyHeader, run_once
from app.core.resources import Resources
from app.game import bots
from app.game.events import RoomEvent, publish_quietly
from app.models import ACTIVE_ROUND_STATUSES, Round, RoundStatus, User
from app.rooms import custom, live, service
from app.schemas.rooms import (
    AdminRoomDetailOut,
    AdminRoomIn,
    AdminRoomOut,
    CustomRoomIn,
    InviteOut,
    JoinOut,
    LiveRoomOut,
    LockQuestionsIn,
    MemberOut,
    MembersOut,
    RoomOut,
    SimulatorFillIn,
    SimulatorFillOut,
)

router = APIRouter(prefix="/rooms", tags=["rooms"])
admin_router = APIRouter()


@router.get("", response_model=list[RoomOut])
async def list_rooms(context: PlayerDep, db: DbDep, resources: ResourcesDep) -> list[RoomOut]:
    user_id = context.user.id
    missing = await service.missing_open_sizes(db)
    if missing:
        await service.ensure_open_rooms(db, resources.settings, missing)
        await db.commit()
    rooms = await service.list_for_player(db, user_id)
    return [RoomOut.build(room, joined=joined, viewer_id=user_id) for room, joined in rooms]


@router.post("/custom", response_model=JoinOut, status_code=status.HTTP_201_CREATED)
async def create_custom(
    data: CustomRoomIn,
    context: PlayerDep,
    db: DbDep,
    resources: ResourcesDep,
    idempotency_key: IdempotencyKeyHeader,
) -> JoinOut:
    host_id = context.user.id

    async def action() -> Applied:
        room, balance, events = await custom.create_custom_room(
            db, resources.limiter, resources.settings, host_id, data.size, data.winners
        )
        return await _seat_reply(db, room, balance, events, host_id, joined=True)

    applied = await run_once(
        db, host_id, idempotency_key, "rooms.custom", data.model_dump(), action
    )
    await publish_quietly(resources.redis, applied.events)
    return JoinOut.model_validate(applied.body)


@router.get("/invites/{code}", response_model=InviteOut)
async def read_invite(
    code: str,
    context: PlayerDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> InviteOut:
    user_id = context.user.id
    room = await custom.room_for_invite(
        db, resources.limiter, resources.settings, code, user_id, ip_address
    )
    joined = await service.seat_of(db, room.id, user_id) is not None
    if await service.was_removed(db, room.id, user_id) and not joined:
        raise service.removed_from_room()
    active = room.status in ACTIVE_ROUND_STATUSES
    if not active or (room.status != RoundStatus.OPEN and not joined):
        raise service.room_not_open()
    host = await db.get_one(User, room.created_by)
    return InviteOut(
        room_id=room.id,
        host_name=host.display_name,
        size=room.size,
        winner_places=room.winner_places,
        entry_fee=room.entry_fee,
        seats_taken=room.seats_taken,
        expires_at=room.expires_at,
        fairness_code=room.draw_commitment,
        joined=joined,
    )


@router.post("/invites/{code}/join", response_model=JoinOut)
async def join_invite(
    code: str,
    context: PlayerDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
    idempotency_key: IdempotencyKeyHeader,
) -> JoinOut:
    user_id = context.user.id
    room = await custom.room_for_invite(
        db, resources.limiter, resources.settings, code, user_id, ip_address
    )
    return await _change_seat(
        db, resources, user_id, room.id, idempotency_key, joining=True, via_invite=True
    )


@router.get("/{room_id}", response_model=RoomOut)
async def read_room(room_id: uuid.UUID, context: PlayerDep, db: DbDep) -> RoomOut:
    user_id = context.user.id
    room = await db.get(Round, room_id)
    if room is None:
        raise service.room_not_found()
    seat = await service.seat_of(db, room_id, user_id)
    if room.is_private and seat is None:
        raise service.room_not_found()
    return RoomOut.build(room, joined=seat is not None, viewer_id=user_id)


@router.get("/{room_id}/members", response_model=MembersOut)
async def read_members(room_id: uuid.UUID, context: PlayerDep, db: DbDep) -> MembersOut:
    user_id = context.user.id
    room = await db.get(Round, room_id)
    if room is None or not room.is_private or await service.seat_of(db, room_id, user_id) is None:
        raise service.room_not_found()
    return MembersOut(
        players=[
            MemberOut(
                entry_id=seat.id,
                display_name=player.display_name,
                is_you=player.id == user_id,
                is_host=player.id == room.created_by,
            )
            for seat, player in await custom.members(db, room_id)
        ]
    )


@router.post("/{room_id}/members/{entry_id}/remove", response_model=RoomOut)
async def remove_player(
    room_id: uuid.UUID,
    entry_id: uuid.UUID,
    context: PlayerDep,
    db: DbDep,
    resources: ResourcesDep,
    idempotency_key: IdempotencyKeyHeader,
) -> RoomOut:
    host_id = context.user.id

    async def action() -> Applied:
        room, events = await custom.remove_member(db, host_id, room_id, entry_id)
        await db.refresh(room)
        body = RoomOut.build(room, joined=True, viewer_id=host_id)
        return Applied(body.model_dump(mode="json"), events)

    scope = f"rooms.remove:{room_id}:{entry_id}"
    applied = await run_once(db, host_id, idempotency_key, scope, {}, action)
    await publish_quietly(resources.redis, applied.events)
    return RoomOut.model_validate(applied.body)


async def _seat_reply(
    db: AsyncSession,
    room: Round,
    balance: int,
    events: list[RoomEvent],
    user_id: uuid.UUID,
    *,
    joined: bool,
) -> Applied:
    await db.refresh(room)
    body = JoinOut(room=RoomOut.build(room, joined=joined, viewer_id=user_id), balance=balance)
    return Applied(body.model_dump(mode="json"), events)


async def _change_seat(
    db: AsyncSession,
    resources: Resources,
    user_id: uuid.UUID,
    room_id: uuid.UUID,
    key: str,
    *,
    joining: bool,
    via_invite: bool = False,
) -> JoinOut:
    await resources.limiter.hit(
        "seat", str(user_id), resources.settings.joins_per_minute_per_player, 60
    )

    async def action() -> Applied:
        if joining:
            room, balance, events = await service.join_room(
                db, resources.settings, user_id, room_id, via_invite=via_invite
            )
        else:
            room, balance, events = await service.leave_room(
                db, resources.settings, user_id, room_id
            )
        return await _seat_reply(db, room, balance, events, user_id, joined=joining)

    scope = f"rooms.{'join' if joining else 'leave'}:{room_id}"
    applied = await run_once(db, user_id, key, scope, {}, action)
    await publish_quietly(resources.redis, applied.events)
    return JoinOut.model_validate(applied.body)


@router.post("/{room_id}/join", response_model=JoinOut)
async def join(
    room_id: uuid.UUID,
    context: PlayerDep,
    db: DbDep,
    resources: ResourcesDep,
    idempotency_key: IdempotencyKeyHeader,
) -> JoinOut:
    return await _change_seat(
        db, resources, context.user.id, room_id, idempotency_key, joining=True
    )


@router.post("/{room_id}/leave", response_model=JoinOut)
async def leave(
    room_id: uuid.UUID,
    context: PlayerDep,
    db: DbDep,
    resources: ResourcesDep,
    idempotency_key: IdempotencyKeyHeader,
) -> JoinOut:
    return await _change_seat(
        db, resources, context.user.id, room_id, idempotency_key, joining=False
    )


@admin_router.get("/rooms", response_model=list[AdminRoomOut])
async def admin_rooms(
    db: DbDep,
    state: Annotated[RoundStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AdminRoomOut]:
    query = select(Round).order_by(Round.created_at.desc(), Round.id)
    if state is not None:
        query = query.where(Round.status == state)
    rows = await db.execute(query.limit(limit).offset(offset))
    return [AdminRoomOut.model_validate(row) for row in rows.scalars()]


@admin_router.get("/rooms/live", response_model=list[LiveRoomOut])
async def admin_live_rooms(db: DbDep, resources: ResourcesDep) -> list[LiveRoomOut]:
    return await live.describe(db, resources.redis, await live.live_rooms(db))


@admin_router.get("/rooms/{room_id}", response_model=AdminRoomDetailOut)
async def admin_read_room(
    room_id: uuid.UUID, db: DbDep, resources: ResourcesDep
) -> AdminRoomDetailOut:
    room = await db.get(Round, room_id)
    if room is None:
        raise service.room_not_found()
    [described] = await live.describe(db, resources.redis, [room])
    return AdminRoomDetailOut(**described.model_dump(), seats=await live.seats(db, room_id))


@admin_router.post("/rooms", response_model=AdminRoomOut, status_code=status.HTTP_201_CREATED)
async def admin_create_room(
    data: AdminRoomIn, context: AdminDep, db: DbDep, resources: ResourcesDep
) -> AdminRoomOut:
    room = await service.create_room(
        db, resources.settings, context.user.id, data.size, data.question_ids
    )
    await db.commit()
    return AdminRoomOut.model_validate(room)


@admin_router.put("/rooms/{room_id}/questions", response_model=AdminRoomOut)
async def admin_lock_questions(
    room_id: uuid.UUID,
    data: LockQuestionsIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
) -> AdminRoomOut:
    admin_id = context.user.id
    room = await service.lock_round(db, room_id)
    await service.lock_question_set(db, resources.settings, room, data.question_ids)
    record_event(
        db,
        "room.questions_locked",
        actor_user_id=admin_id,
        target_type="room",
        target_id=str(room_id),
    )
    await db.commit()
    return AdminRoomOut.model_validate(room)


@admin_router.post("/rooms/{room_id}/cancel", response_model=AdminRoomOut)
async def admin_cancel_room(
    room_id: uuid.UUID,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
    idempotency_key: IdempotencyKeyHeader,
) -> AdminRoomOut:
    admin_id = context.user.id

    async def action() -> Applied:
        room = await service.lock_round(db, room_id)
        events = await service.cancel_locked_round(db, resources.settings, room, "admin")
        if not events:
            raise AppError("room_closed", "This room has already ended.", 409)
        record_event(
            db,
            "room.cancel_requested",
            actor_user_id=admin_id,
            target_type="room",
            target_id=str(room_id),
            ip_address=ip_address,
        )
        await db.flush()
        await db.refresh(room)
        return Applied(AdminRoomOut.model_validate(room).model_dump(mode="json"), events)

    applied = await run_once(db, admin_id, idempotency_key, f"rooms.cancel:{room_id}", {}, action)
    await publish_quietly(resources.redis, applied.events)
    return AdminRoomOut.model_validate(applied.body)


@admin_router.post("/simulator/rooms/{room_id}/fill", response_model=SimulatorFillOut)
async def simulator_fill(
    room_id: uuid.UUID,
    data: SimulatorFillIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
) -> SimulatorFillOut:
    admin_id = context.user.id
    room, added, events = await bots.fill_with_bots(db, resources.settings, room_id, data.count)
    record_event(
        db,
        "simulator.filled",
        actor_user_id=admin_id,
        target_type="room",
        target_id=str(room_id),
        details={"bots": added},
    )
    await db.commit()
    await db.refresh(room)
    await publish_quietly(resources.redis, events)
    return SimulatorFillOut(room=AdminRoomOut.model_validate(room), bots_added=added)
