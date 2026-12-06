import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.config import Settings
from app.core.errors import AppError, unauthorized
from app.core.ratelimit import RateLimiter
from app.game import messages
from app.game.events import RoomEvent
from app.ledger import service as ledger
from app.models import Registration, RegistrationStatus, Round, RoundStatus, User
from app.questions import game_settings
from app.rooms import gate, seeds, service
from app.rooms.rules import max_winners

INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
INVITE_LENGTH = 8


def new_invite_code() -> str:
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_LENGTH))


def normalize_invite(raw: str) -> str:
    return "".join(character for character in raw.upper() if character.isalnum())


def invite_not_found() -> AppError:
    return AppError("invite_not_found", "That invite code is not valid.", 404)


async def find_by_invite(db: AsyncSession, raw_code: str) -> Round | None:
    code = normalize_invite(raw_code)
    if len(code) != INVITE_LENGTH:
        return None
    query = select(Round).where(Round.invite_code == code, Round.is_private)
    return (await db.execute(query)).scalar_one_or_none()


async def room_for_invite(
    db: AsyncSession,
    limiter: RateLimiter,
    settings: Settings,
    raw_code: str,
    user_id: uuid.UUID,
    ip_address: str | None,
) -> Round:
    guesses = (
        ("invite_user", str(user_id), settings.invite_guesses_per_player),
        ("invite_ip", ip_address or "unknown", settings.invite_guesses_per_ip),
    )
    for scope, subject, limit in guesses:
        await limiter.hit(scope, subject, limit, settings.invite_guess_window_seconds)
    room = await find_by_invite(db, raw_code)
    if room is None:
        raise invite_not_found()
    for scope, subject, _ in guesses:
        await limiter.forgive(scope, subject)
    return room


async def _unused_code(db: AsyncSession) -> str:
    for _ in range(5):
        code = new_invite_code()
        if await find_by_invite(db, code) is None:
            return code
    raise AppError("service_unavailable", "Could not create an invite code. Try again.", 503)


async def check_daily_private_games(db: AsyncSession) -> None:
    allowed = (await game_settings.load(db)).private_games_per_day
    query = (
        select(func.count())
        .select_from(Round)
        .where(
            Round.is_private,
            Round.created_at > datetime.now(UTC) - timedelta(days=1),
            Round.status != RoundStatus.CANCELLED,
        )
    )
    if (await db.execute(query)).scalar_one() >= allowed:
        raise AppError(
            "private_games_full", "Private games are full for today. Join a public room.", 409
        )


async def create_custom_room(
    db: AsyncSession,
    limiter: RateLimiter,
    settings: Settings,
    host_id: uuid.UUID,
    size: int,
    winners: int,
) -> tuple[Round, int, list[RoomEvent]]:
    if winners > max_winners(size):
        raise AppError(
            "invalid_winner_count",
            f"A {size}-player room can have at most {max_winners(size)} winners.",
            422,
        )
    if not (await ledger.lock_user(db, host_id)).is_active:
        raise unauthorized()
    if await service.active_room_of(db, host_id) is not None:
        raise AppError("already_in_room", "Finish or leave your other room first.", 409)
    await gate.ensure_accepting_games(db)
    await check_daily_private_games(db)
    room = Round(
        id=uuid.uuid4(),
        size=size,
        winner_places=winners,
        status=RoundStatus.OPEN,
        entry_fee=settings.entry_fee_coins,
        seats_taken=0,
        auto_managed=False,
        questions_locked=False,
        has_bots=False,
        is_private=True,
        invite_code=await _unused_code(db),
        created_by=host_id,
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.custom_room_fill_seconds),
        **seeds.new_draw_fields(settings),
    )
    db.add(room)
    await db.flush()
    await service.require_questions(db, settings, room)
    if await ledger.balance_of(db, host_id) < room.entry_fee:
        raise ledger.insufficient_coins()
    await limiter.hit("custom_create", str(host_id), settings.custom_rooms_per_hour, 3600)
    events = await service.take_seat(db, settings, room, host_id, room.entry_fee)
    record_event(
        db,
        "room.custom_created",
        actor_user_id=host_id,
        target_type="room",
        target_id=str(room.id),
        details={"size": size, "winners": winners},
    )
    return room, await ledger.balance_of(db, host_id), events


async def members(db: AsyncSession, room_id: uuid.UUID) -> list[tuple[Registration, User]]:
    query = (
        select(Registration, User)
        .join(User, User.id == Registration.user_id)
        .where(
            Registration.round_id == room_id,
            Registration.status == RegistrationStatus.JOINED,
        )
        .order_by(Registration.joined_at, Registration.id)
    )
    return [(seat, user) for seat, user in await db.execute(query)]


async def remove_member(
    db: AsyncSession, host_id: uuid.UUID, room_id: uuid.UUID, entry_id: uuid.UUID
) -> tuple[Round, list[RoomEvent]]:
    room = await service.lock_round(db, room_id)
    if not room.is_private or await service.seat_of(db, room_id, host_id) is None:
        raise service.room_not_found()
    if room.created_by != host_id:
        raise AppError("not_host", "Only the host can remove players.", 403)
    if room.status != RoundStatus.OPEN:
        raise AppError("room_locked", "Players cannot be removed after the room is full.", 409)
    seat = await db.get(Registration, entry_id, populate_existing=True)
    if seat is None or seat.round_id != room_id or seat.status != RegistrationStatus.JOINED:
        raise AppError("not_joined", "That player is not in this room.", 409)
    if seat.user_id == host_id:
        raise AppError("host_cannot_be_removed", "The host cannot be removed.", 409)
    seat.status = RegistrationStatus.REMOVED
    seat.closed_at = datetime.now(UTC)
    service.refund_seat(db, seat)
    room.seats_taken -= 1
    record_event(
        db,
        "room.player_removed",
        actor_user_id=host_id,
        target_type="room",
        target_id=str(room_id),
        details={"entry_id": str(entry_id)},
    )
    await db.flush()
    return room, [(room.id, messages.seats(room))]
