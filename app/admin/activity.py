import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import ColumnElement, func, select

from app.core.deps import AdminDep, DbDep
from app.models import AuditEvent, User, UserRole
from app.schemas.staff import ActivityOut, ActivityPage

admin_router = APIRouter()


def visible_to(user: User) -> list[ColumnElement[bool]]:
    if user.role == UserRole.SUPER_ADMIN:
        return []
    if user.role == UserRole.ADMIN:
        return [User.role.in_((UserRole.ADMIN, UserRole.MODERATOR))]
    return [AuditEvent.actor_user_id == user.id]


@admin_router.get("/audit", response_model=ActivityPage)
async def activity_log(
    context: AdminDep,
    db: DbDep,
    action: Annotated[str | None, Query(max_length=64)] = None,
    actor_id: uuid.UUID | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ActivityPage:
    conditions = visible_to(context.user)
    if action is not None:
        conditions.append(AuditEvent.action == action)
    if actor_id is not None:
        conditions.append(AuditEvent.actor_user_id == actor_id)
    if since is not None:
        conditions.append(AuditEvent.created_at >= since)
    if until is not None:
        conditions.append(AuditEvent.created_at <= until)
    joined = AuditEvent.actor_user_id == User.id
    counted = (
        select(func.count()).select_from(AuditEvent).outerjoin(User, joined).where(*conditions)
    )
    total = (await db.execute(counted)).scalar_one()
    rows = await db.execute(
        select(AuditEvent, User)
        .outerjoin(User, joined)
        .where(*conditions)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id)
        .limit(limit)
        .offset(offset)
    )
    return ActivityPage(
        items=[
            ActivityOut(
                id=event.id,
                actor_user_id=event.actor_user_id,
                actor_name=actor.display_name if actor else None,
                actor_role=actor.role if actor else None,
                action=event.action,
                target_type=event.target_type,
                target_id=event.target_id,
                ip_address=event.ip_address,
                details=event.details,
                created_at=event.created_at,
            )
            for event, actor in rows
        ],
        total=total,
    )
