from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import ColumnElement, Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import CoinEntry, CoinEntryKind, User
from app.schemas.coins import CoinDayOut, CoinReportOut, CoinStaffOut, CoinTotalsOut

DEFAULT_DAYS = 30
MAX_DAYS = 366


def period(since: date | None, until: date | None) -> tuple[date, date]:
    last = until or datetime.now(UTC).date()
    first = since or last - timedelta(days=DEFAULT_DAYS - 1)
    if not 0 <= (last - first).days < MAX_DAYS:
        raise AppError("invalid_period", f"Choose a period of 1 to {MAX_DAYS} days.", 422)
    return first, last


def _sum(kind: CoinEntryKind, *extra: ColumnElement[bool]) -> ColumnElement[int]:
    total = func.sum(func.abs(CoinEntry.amount)).filter(CoinEntry.kind == kind, *extra)
    return func.coalesce(total, 0)


def _totals() -> list[ColumnElement[int]]:
    adjustment = CoinEntryKind.ADMIN_ADJUSTMENT
    signup = _sum(CoinEntryKind.SIGNUP_GRANT)
    charged = _sum(CoinEntryKind.ENTRY_CHARGE)
    refunded = _sum(CoinEntryKind.ENTRY_REFUND)
    added = _sum(adjustment, CoinEntry.amount > 0)
    removed = _sum(adjustment, CoinEntry.amount < 0)
    return [
        signup.label("signup_given"),
        charged.label("entry_charged"),
        refunded.label("entry_refunded"),
        added.label("staff_added"),
        removed.label("staff_removed"),
        (signup + added).label("given"),
        (charged - refunded).label("spent"),
    ]


async def coin_report(db: AsyncSession, since: date | None, until: date | None) -> CoinReportOut:
    first, last = period(since, until)
    start = datetime.combine(first, time.min, UTC)
    end = datetime.combine(last + timedelta(days=1), time.min, UTC)
    within = [CoinEntry.created_at >= start, CoinEntry.created_at < end]

    totals = (await db.execute(select(*_totals()).where(*within))).one()
    day = cast(func.timezone("UTC", CoinEntry.created_at), Date).label("day")
    days = await db.execute(select(day, *_totals()).where(*within).group_by(day).order_by(day))
    adjustment = CoinEntryKind.ADMIN_ADJUSTMENT
    staff = await db.execute(
        select(
            CoinEntry.created_by,
            User.display_name,
            User.role,
            func.count(),
            _sum(adjustment, CoinEntry.amount > 0),
            _sum(adjustment, CoinEntry.amount < 0),
        )
        .outerjoin(User, User.id == CoinEntry.created_by)
        .where(CoinEntry.kind == adjustment, *within)
        .group_by(CoinEntry.created_by, User.display_name, User.role)
        .order_by(func.count().desc(), User.display_name)
    )
    held = (await db.execute(select(func.coalesce(func.sum(CoinEntry.amount), 0)))).scalar_one()
    return CoinReportOut(
        since=first,
        until=last,
        totals=CoinTotalsOut(**dict(totals._mapping)),
        days=[CoinDayOut(**dict(row._mapping)) for row in days],
        staff=[
            CoinStaffOut(
                staff_id=staff_id,
                name=name,
                role=role,
                changes=changes,
                added=added,
                removed=removed,
            )
            for staff_id, name, role, changes, added, removed in staff
        ],
        held_by_players=int(held),
    )
