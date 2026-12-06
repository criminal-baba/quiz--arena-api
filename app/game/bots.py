import asyncio
import random
import uuid

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.core.resources import Resources
from app.game.answers import record_answer
from app.game.events import RoomEvent, publish_quietly
from app.game.state import now_ms
from app.models import (
    ACTIVE_ROUND_STATUSES,
    Registration,
    RegistrationStatus,
    Round,
    RoundStatus,
    User,
    UserRole,
)
from app.rooms import gate
from app.rooms import service as rooms

UNUSABLE_HASH = "!"
ANSWER_CHANCE = 0.9
CORRECT_CHANCE = 0.6
EARLIEST_FRACTION = 0.15
LATEST_FRACTION = 0.75
_dice = random.SystemRandom()


def require_simulator(settings: Settings) -> None:
    if settings.environment == "production":
        raise AppError("simulator_disabled", "Bots are not allowed in production.", 403)


async def _free_bots(db: AsyncSession, count: int) -> list[User]:
    busy = exists().where(
        Registration.user_id == User.id,
        Registration.status == RegistrationStatus.JOINED,
        Registration.round_id == Round.id,
        Round.status.in_(ACTIVE_ROUND_STATUSES),
    )
    query = (
        select(User)
        .where(User.is_bot, User.is_active, ~busy)
        .order_by(User.display_name)
        .limit(count)
        .with_for_update(skip_locked=True, key_share=True)
    )
    return list((await db.execute(query)).scalars())


async def _create_bots(db: AsyncSession, count: int) -> list[User]:
    existing = (await db.execute(select(func.count()).where(User.is_bot))).scalar_one()
    created = [
        User(
            id=uuid.uuid4(),
            role=UserRole.PLAYER,
            display_name=f"Bot {existing + number:03d}",
            password_hash=UNUSABLE_HASH,
            is_bot=True,
        )
        for number in range(1, count + 1)
    ]
    db.add_all(created)
    await db.flush()
    return created


async def fill_with_bots(
    db: AsyncSession, settings: Settings, round_id: uuid.UUID, count: int | None = None
) -> tuple[Round, int, list[RoomEvent]]:
    require_simulator(settings)
    await gate.ensure_accepting_games(db)
    room = await rooms.lock_round(db, round_id)
    if room.status != RoundStatus.OPEN:
        raise rooms.room_not_open()
    await rooms.require_questions(db, settings, room)
    free_seats = room.size - room.seats_taken
    wanted = free_seats if count is None else min(count, free_seats)
    bots = await _free_bots(db, wanted)
    if len(bots) < wanted:
        bots += await _create_bots(db, wanted - len(bots))
    room.has_bots = True
    events: list[RoomEvent] = []
    for bot in bots:
        events = await rooms.take_seat(db, settings, room, bot.id, fee=0)
    return room, len(bots), events


async def _answer_as(
    resources: Resources,
    round_id: uuid.UUID,
    bot_id: uuid.UUID,
    position: int,
    correct_index: int,
) -> None:
    if _dice.random() > ANSWER_CHANCE:
        return
    delay = _dice.uniform(EARLIEST_FRACTION, LATEST_FRACTION)
    await asyncio.sleep(delay * resources.settings.question_seconds)
    wrong = [index for index in range(4) if index != correct_index]
    choice = correct_index if _dice.random() < CORRECT_CHANCE else _dice.choice(wrong)
    await record_answer(
        resources, round_id, bot_id, position, choice, await now_ms(resources.redis)
    )


async def play_question(
    resources: Resources,
    round_id: uuid.UUID,
    bot_ids: list[uuid.UUID],
    position: int,
    correct_index: int,
) -> None:
    async with asyncio.TaskGroup() as group:
        for bot_id in bot_ids:
            group.create_task(_answer_as(resources, round_id, bot_id, position, correct_index))


async def fill_waiting_rooms(resources: Resources) -> tuple[int, int]:
    require_simulator(resources.settings)
    async with resources.session_factory() as db:
        waiting = list(
            (
                await db.execute(
                    select(Round.id)
                    .where(Round.status == RoundStatus.OPEN, Round.seats_taken > 0)
                    .order_by(Round.size)
                )
            ).scalars()
        )
    total = 0
    for round_id in waiting:
        async with resources.session_factory() as db:
            _, added, events = await fill_with_bots(db, resources.settings, round_id)
            await db.commit()
        await publish_quietly(resources.redis, events)
        total += added
    return len(waiting), total
