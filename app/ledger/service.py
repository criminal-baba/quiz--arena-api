import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.errors import AppError
from app.models import CoinEntry, CoinEntryKind, Round, User, UserRole


def insufficient_coins() -> AppError:
    return AppError("insufficient_coins", "There are not enough coins.", 409)


async def lock_user(db: AsyncSession, user_id: uuid.UUID) -> User:
    query = (
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await db.execute(query)).scalar_one()


async def balance_of(db: AsyncSession, user_id: uuid.UUID) -> int:
    query = select(func.coalesce(func.sum(CoinEntry.amount), 0)).where(CoinEntry.user_id == user_id)
    return int((await db.execute(query)).scalar_one())


def add_entry(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    amount: int,
    kind: CoinEntryKind,
    reference: str,
    round_id: uuid.UUID | None = None,
    note: str | None = None,
    created_by: uuid.UUID | None = None,
) -> None:
    if amount == 0:
        return
    db.add(
        CoinEntry(
            user_id=user_id,
            amount=amount,
            kind=kind,
            reference=reference,
            round_id=round_id,
            note=note,
            created_by=created_by,
        )
    )


def grant_signup_coins(db: AsyncSession, user_id: uuid.UUID, amount: int) -> None:
    add_entry(
        db,
        user_id=user_id,
        amount=amount,
        kind=CoinEntryKind.SIGNUP_GRANT,
        reference=f"signup:{user_id}",
    )


async def entries_for(
    db: AsyncSession, user_id: uuid.UUID, limit: int, before: int | None
) -> list[tuple[CoinEntry, int | None]]:
    query = (
        select(CoinEntry, Round.size)
        .outerjoin(Round, Round.id == CoinEntry.round_id)
        .where(CoinEntry.user_id == user_id)
    )
    if before is not None:
        query = query.where(CoinEntry.sequence < before)
    query = query.order_by(CoinEntry.sequence.desc()).limit(limit)
    return [(entry, size) for entry, size in await db.execute(query)]


async def player_id_by_phone(db: AsyncSession, phone: str) -> uuid.UUID:
    found = await db.execute(
        select(User.id).where(User.phone == phone, User.role == UserRole.PLAYER, ~User.is_bot)
    )
    user_id = found.scalar_one_or_none()
    if user_id is None:
        raise AppError("player_not_found", "No player has that phone number.", 404)
    return user_id


async def adjust_balance(
    db: AsyncSession,
    *,
    admin_id: uuid.UUID,
    user_id: uuid.UUID,
    amount: int,
    note: str,
    ip_address: str | None,
) -> int:
    await lock_user(db, user_id)
    balance = await balance_of(db, user_id)
    if balance + amount < 0:
        raise insufficient_coins()
    add_entry(
        db,
        user_id=user_id,
        amount=amount,
        kind=CoinEntryKind.ADMIN_ADJUSTMENT,
        reference=f"adjust:{uuid.uuid4()}",
        note=note,
        created_by=admin_id,
    )
    record_event(
        db,
        "coins.adjusted",
        actor_user_id=admin_id,
        target_type="user",
        target_id=str(user_id),
        ip_address=ip_address,
        details={"amount": amount, "note": note},
    )
    return balance + amount
