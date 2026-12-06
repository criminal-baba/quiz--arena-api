import random
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.config import Settings
from app.core.errors import AppError, unauthorized
from app.game import messages
from app.game.events import RoomEvent
from app.ledger import service as ledger
from app.models import (
    ACTIVE_ROUND_STATUSES,
    CoinEntryKind,
    Question,
    Registration,
    RegistrationStatus,
    Round,
    RoundQuestion,
    RoundStatus,
)
from app.questions import picking, usage
from app.questions import service as questions
from app.rooms import gate, seeds
from app.rooms.rules import (
    OPTIONS_PER_QUESTION,
    QUESTIONS_PER_GAME,
    ROOM_SIZES,
    WINNER_PLACES,
)

_shuffler = random.SystemRandom()


def allow_samples(settings: Settings) -> bool:
    return settings.environment != "production"


def room_not_found() -> AppError:
    return AppError("not_found", "That room does not exist.", 404)


def room_not_open() -> AppError:
    return AppError("room_not_open", "This room is no longer open.", 409)


async def lock_round(db: AsyncSession, round_id: uuid.UUID) -> Round:
    query = (
        select(Round)
        .where(Round.id == round_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    room = (await db.execute(query)).scalar_one_or_none()
    if room is None:
        raise room_not_found()
    return room


async def ensure_open_rooms(
    db: AsyncSession, settings: Settings, sizes: tuple[int, ...] = ROOM_SIZES
) -> None:
    for size in sizes:
        await db.execute(
            insert(Round)
            .values(
                id=uuid.uuid4(),
                size=size,
                winner_places=WINNER_PLACES[size],
                status=RoundStatus.OPEN,
                entry_fee=settings.entry_fee_coins,
                auto_managed=True,
                **seeds.new_draw_fields(settings),
            )
            .on_conflict_do_nothing()
        )


async def missing_open_sizes(db: AsyncSession) -> tuple[int, ...]:
    query = select(Round.size).where(Round.status == RoundStatus.OPEN, Round.auto_managed)
    present = set((await db.execute(query)).scalars())
    return tuple(size for size in ROOM_SIZES if size not in present)


async def active_room_of(db: AsyncSession, user_id: uuid.UUID) -> Round | None:
    query = (
        select(Round)
        .join(Registration, Registration.round_id == Round.id)
        .where(
            Registration.user_id == user_id,
            Registration.status == RegistrationStatus.JOINED,
            Round.status.in_(ACTIVE_ROUND_STATUSES),
        )
    )
    return (await db.execute(query)).scalars().first()


async def seat_of(db: AsyncSession, round_id: uuid.UUID, user_id: uuid.UUID) -> Registration | None:
    query = select(Registration).where(
        Registration.round_id == round_id,
        Registration.user_id == user_id,
        Registration.status == RegistrationStatus.JOINED,
    )
    return (await db.execute(query)).scalar_one_or_none()


async def list_for_player(db: AsyncSession, user_id: uuid.UUID) -> list[tuple[Round, bool]]:
    mine = await active_room_of(db, user_id)
    query = select(Round).where(Round.status == RoundStatus.OPEN, ~Round.is_private)
    rooms = list((await db.execute(query.order_by(Round.size, Round.created_at))).scalars())
    if mine is not None and mine.id not in {room.id for room in rooms}:
        rooms.insert(0, mine)
    return [(room, mine is not None and room.id == mine.id) for room in rooms]


async def save_question_set(db: AsyncSession, room: Round, chosen: list[Question]) -> None:
    await db.execute(delete(RoundQuestion).where(RoundQuestion.round_id == room.id))
    for position, item in enumerate(chosen, start=1):
        order = _shuffler.sample(range(OPTIONS_PER_QUESTION), OPTIONS_PER_QUESTION)
        db.add(
            RoundQuestion(
                round_id=room.id,
                position=position,
                question_id=item.id,
                text_en=item.text_en,
                text_bn=item.text_bn,
                options_en=[item.options_en[index] for index in order],
                options_bn=[item.options_bn[index] for index in order],
                correct_index=order.index(item.correct_index),
            )
        )
    await db.flush()
    await usage.reserve(db, room.id, [item.id for item in chosen])


def removed_from_room() -> AppError:
    return AppError("removed_from_room", "The host removed you from this room.", 403)


def not_enough_questions() -> AppError:
    return AppError("not_enough_questions", "There are not enough questions to play.", 409)


async def require_questions(db: AsyncSession, settings: Settings, room: Round) -> None:
    if room.questions_locked:
        return
    available = await questions.count_selectable(
        db, allow_samples(settings), limit=QUESTIONS_PER_GAME
    )
    if available < QUESTIONS_PER_GAME:
        raise not_enough_questions()


async def take_seat(
    db: AsyncSession, settings: Settings, room: Round, user_id: uuid.UUID, fee: int
) -> list[RoomEvent]:
    now = datetime.now(UTC)
    if room.draw_commitment is None and room.seats_taken == 0:
        for name, value in seeds.new_draw_fields(settings).items():
            setattr(room, name, value)
    seat = Registration(
        id=uuid.uuid4(),
        round_id=room.id,
        user_id=user_id,
        status=RegistrationStatus.JOINED,
        fee_paid=fee,
        joined_at=now,
    )
    db.add(seat)
    await db.flush()
    ledger.add_entry(
        db,
        user_id=user_id,
        amount=-fee,
        kind=CoinEntryKind.ENTRY_CHARGE,
        reference=f"entry:{seat.id}",
        round_id=room.id,
    )
    room.seats_taken += 1
    if room.expires_at is None:
        room.expires_at = now + timedelta(seconds=settings.room_fill_timeout_seconds)
    events: list[RoomEvent] = [(room.id, messages.seats(room))]
    if room.seats_taken == room.size:
        await _close_full_room(db, settings, room, now)
        events.append((room.id, messages.ready()))
    await db.flush()
    return events


async def _close_full_room(
    db: AsyncSession, settings: Settings, room: Round, now: datetime
) -> None:
    if not room.questions_locked:
        chosen = await picking.pick_for_room(db, room, allow_samples(settings))
        if not chosen:
            raise not_enough_questions()
        await save_question_set(db, room, chosen)
    room.status = RoundStatus.READY
    room.filled_at = now
    room.expires_at = None
    await db.flush()
    if room.auto_managed:
        await ensure_open_rooms(db, settings, (room.size,))


async def was_removed(db: AsyncSession, round_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    query = select(Registration.id).where(
        Registration.round_id == round_id,
        Registration.user_id == user_id,
        Registration.status == RegistrationStatus.REMOVED,
    )
    return (await db.execute(query)).first() is not None


async def join_room(
    db: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    round_id: uuid.UUID,
    *,
    via_invite: bool = False,
) -> tuple[Round, int, list[RoomEvent]]:
    if not (await ledger.lock_user(db, user_id)).is_active:
        raise unauthorized()
    current = await active_room_of(db, user_id)
    if current is not None:
        if current.id == round_id:
            raise AppError("already_joined", "You are already in this room.", 409)
        raise AppError("already_in_room", "Finish or leave your other room first.", 409)
    await gate.ensure_accepting_games(db)
    room = await lock_round(db, round_id)
    if room.is_private != via_invite:
        raise room_not_found()
    if via_invite and await was_removed(db, round_id, user_id):
        raise removed_from_room()
    expired = room.expires_at is not None and room.expires_at <= datetime.now(UTC)
    if room.status != RoundStatus.OPEN or expired:
        raise room_not_open()
    await require_questions(db, settings, room)
    if await ledger.balance_of(db, user_id) < room.entry_fee:
        raise ledger.insufficient_coins()
    events = await take_seat(db, settings, room, user_id, room.entry_fee)
    return room, await ledger.balance_of(db, user_id), events


async def leave_room(
    db: AsyncSession, settings: Settings, user_id: uuid.UUID, round_id: uuid.UUID
) -> tuple[Round, int, list[RoomEvent]]:
    await ledger.lock_user(db, user_id)
    room = await lock_round(db, round_id)
    seat = await seat_of(db, round_id, user_id)
    if seat is None:
        raise AppError("not_joined", "You are not in this room.", 409)
    if room.status != RoundStatus.OPEN:
        raise AppError("room_locked", "You cannot leave after the room is full.", 409)
    if room.is_private and room.created_by == user_id:
        events = await cancel_locked_round(db, settings, room, "host_left")
        return room, await ledger.balance_of(db, user_id), events
    events = await release_seat(db, room, seat)
    return room, await ledger.balance_of(db, user_id), events


async def release_seat(db: AsyncSession, room: Round, seat: Registration) -> list[RoomEvent]:
    seat.status = RegistrationStatus.LEFT
    seat.closed_at = datetime.now(UTC)
    refund_seat(db, seat)
    room.seats_taken -= 1
    if room.seats_taken == 0:
        room.expires_at = None
    await db.flush()
    return [(room.id, messages.seats(room))]


def refund_seat(db: AsyncSession, seat: Registration) -> None:
    ledger.add_entry(
        db,
        user_id=seat.user_id,
        amount=seat.fee_paid,
        kind=CoinEntryKind.ENTRY_REFUND,
        reference=f"refund:{seat.id}",
        round_id=seat.round_id,
    )


async def cancel_locked_round(
    db: AsyncSession, settings: Settings, room: Round, reason: str
) -> list[RoomEvent]:
    if room.status not in ACTIVE_ROUND_STATUSES:
        return []
    now = datetime.now(UTC)
    was_open = room.status == RoundStatus.OPEN
    query = select(Registration).where(
        Registration.round_id == room.id, Registration.status == RegistrationStatus.JOINED
    )
    for seat in (await db.execute(query)).scalars():
        seat.status = RegistrationStatus.REFUNDED
        seat.closed_at = now
        refund_seat(db, seat)
    room.status = RoundStatus.CANCELLED
    room.cancelled_at = now
    room.cancel_reason = reason
    room.expires_at = None
    await db.flush()
    await usage.release(db, room.id)
    if was_open and room.auto_managed:
        await ensure_open_rooms(db, settings, (room.size,))
    record_event(
        db,
        "room.cancelled",
        target_type="room",
        target_id=str(room.id),
        details={"reason": reason},
    )
    return [(room.id, messages.cancelled(reason))]


async def create_room(
    db: AsyncSession,
    settings: Settings,
    admin_id: uuid.UUID,
    size: int,
    question_ids: list[uuid.UUID] | None,
) -> Round:
    room = Round(
        id=uuid.uuid4(),
        size=size,
        winner_places=WINNER_PLACES[size],
        status=RoundStatus.OPEN,
        entry_fee=settings.entry_fee_coins,
        seats_taken=0,
        auto_managed=False,
        created_by=admin_id,
        **seeds.new_draw_fields(settings),
    )
    db.add(room)
    await db.flush()
    if question_ids is not None:
        await lock_question_set(db, settings, room, question_ids)
    record_event(
        db, "room.created", actor_user_id=admin_id, target_type="room", target_id=str(room.id)
    )
    await db.refresh(room)
    return room


async def lock_question_set(
    db: AsyncSession, settings: Settings, room: Round, question_ids: list[uuid.UUID]
) -> None:
    if room.status != RoundStatus.OPEN:
        raise room_not_open()
    chosen = await picking.load_chosen(db, room, question_ids, allow_samples(settings))
    await save_question_set(db, room, chosen)
    room.questions_locked = True
    await db.flush()
