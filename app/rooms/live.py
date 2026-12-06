import uuid

from redis.asyncio import Redis
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.game.state import QUESTION, load_phase
from app.models import Registration, RegistrationStatus, Round, RoundStatus, User
from app.schemas.rooms import AdminRoomOut, LiveRoomOut, RoomSeatOut

MAX_LIVE = 200


async def _counts(db: AsyncSession, room_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    rows = await db.execute(
        select(
            Registration.round_id,
            func.count().filter(~User.is_bot),
            func.count().filter(User.is_bot),
        )
        .join(User, User.id == Registration.user_id)
        .where(
            Registration.round_id.in_(room_ids),
            Registration.status == RegistrationStatus.JOINED,
        )
        .group_by(Registration.round_id)
    )
    return {room_id: (people, bots) for room_id, people, bots in rows}


async def describe(db: AsyncSession, redis: Redis, rooms: list[Round]) -> list[LiveRoomOut]:
    counts = await _counts(db, [room.id for room in rooms])
    described: list[LiveRoomOut] = []
    for room in rooms:
        position = None
        if room.status == RoundStatus.RUNNING:
            phase = await load_phase(redis, room.id)
            if phase is not None:
                position = phase.position if phase.phase == QUESTION else 0
        people, bots = counts.get(room.id, (0, 0))
        described.append(
            LiveRoomOut(
                **AdminRoomOut.model_validate(room).model_dump(),
                real_players=people,
                bots=bots,
                question_position=position,
            )
        )
    return described


async def live_rooms(db: AsyncSession) -> list[Round]:
    in_use = or_(
        Round.status.in_((RoundStatus.READY, RoundStatus.RUNNING)),
        and_(Round.status == RoundStatus.OPEN, Round.seats_taken > 0),
    )
    query = select(Round).where(in_use).order_by(Round.status.desc(), Round.created_at)
    return list((await db.execute(query.limit(MAX_LIVE))).scalars())


async def seats(db: AsyncSession, room_id: uuid.UUID) -> list[RoomSeatOut]:
    rows = await db.execute(
        select(Registration, User)
        .join(User, User.id == Registration.user_id)
        .where(Registration.round_id == room_id)
        .order_by(Registration.joined_at, Registration.id)
    )
    return [
        RoomSeatOut(
            entry_id=seat.id,
            user_id=player.id,
            display_name=player.display_name,
            is_bot=player.is_bot,
            status=seat.status,
            fee_paid=seat.fee_paid,
            joined_at=seat.joined_at,
        )
        for seat, player in rows
    ]
