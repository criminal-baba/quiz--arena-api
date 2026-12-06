import uuid
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.core.errors import AppError
from app.models import Announcement
from app.models.notice import AnnouncementState
from app.schemas.operations import AnnouncementIn, AnnouncementUpdate

SHOWN_AT_ONCE = 10


def _bad_period() -> AppError:
    return AppError("invalid_period", "The end must be after the start and in the future.", 422)


def _in_state(state: AnnouncementState, now: datetime) -> list[ColumnElement[bool]]:
    if state == "upcoming":
        return [Announcement.starts_at > now]
    if state == "ended":
        return [Announcement.ends_at <= now]
    return [Announcement.starts_at <= now, Announcement.ends_at > now]


async def current(db: AsyncSession) -> list[Announcement]:
    query = (
        select(Announcement)
        .where(*_in_state("active", datetime.now(UTC)))
        .order_by(Announcement.starts_at.desc(), Announcement.id)
        .limit(SHOWN_AT_ONCE)
    )
    return list((await db.execute(query)).scalars())


async def list_all(
    db: AsyncSession, state: AnnouncementState | None, limit: int, offset: int
) -> tuple[list[Announcement], int]:
    conditions = [] if state is None else _in_state(state, datetime.now(UTC))
    total = (
        await db.execute(select(func.count()).select_from(Announcement).where(*conditions))
    ).scalar_one()
    rows = await db.execute(
        select(Announcement)
        .where(*conditions)
        .order_by(Announcement.starts_at.desc(), Announcement.id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows.scalars()), total


async def find(db: AsyncSession, announcement_id: uuid.UUID) -> Announcement:
    found = await db.get(Announcement, announcement_id, with_for_update=True)
    if found is None:
        raise AppError("not_found", "That announcement does not exist.", 404)
    return found


def _record(
    db: AsyncSession,
    action: str,
    item: Announcement,
    admin_id: uuid.UUID,
    ip_address: str | None,
) -> None:
    record_event(
        db,
        action,
        actor_user_id=admin_id,
        target_type="announcement",
        target_id=str(item.id),
        ip_address=ip_address,
        details={"title_en": item.title_en},
    )


async def create(
    db: AsyncSession, data: AnnouncementIn, admin_id: uuid.UUID, ip_address: str | None
) -> Announcement:
    now = datetime.now(UTC)
    starts_at = data.starts_at or now
    if data.ends_at <= max(starts_at, now):
        raise _bad_period()
    item = Announcement(
        id=uuid.uuid4(),
        **data.model_dump(exclude={"starts_at"}),
        starts_at=starts_at,
        created_by=admin_id,
    )
    db.add(item)
    await db.flush()
    await db.refresh(item)
    _record(db, "announcement.created", item, admin_id, ip_address)
    return item


async def update(
    db: AsyncSession,
    announcement_id: uuid.UUID,
    data: AnnouncementUpdate,
    admin_id: uuid.UUID,
    ip_address: str | None,
) -> Announcement:
    item = await find(db, announcement_id)
    changes = data.model_dump(exclude_none=True)
    if changes.get("ends_at", item.ends_at) <= changes.get("starts_at", item.starts_at):
        raise _bad_period()
    for name, value in changes.items():
        setattr(item, name, value)
    _record(db, "announcement.updated", item, admin_id, ip_address)
    await db.flush()
    await db.refresh(item)
    return item


async def remove(
    db: AsyncSession, announcement_id: uuid.UUID, admin_id: uuid.UUID, ip_address: str | None
) -> None:
    item = await find(db, announcement_id)
    _record(db, "announcement.removed", item, admin_id, ip_address)
    await db.delete(item)
