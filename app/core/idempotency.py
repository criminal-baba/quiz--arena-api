import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, cast

from fastapi import Header
from sqlalchemy import CursorResult, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.security import hash_token
from app.game.events import RoomEvent
from app.models import IdempotencyKey

KEY_RETENTION = timedelta(hours=48)

IdempotencyKeyHeader = Annotated[
    str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_-]{8,64}$")
]


@dataclass
class Applied:
    body: dict[str, Any]
    events: list[RoomEvent] = field(default_factory=list)


async def run_once(
    db: AsyncSession,
    user_id: uuid.UUID,
    key: str,
    scope: str,
    payload: dict[str, Any],
    action: Callable[[], Awaitable[Applied]],
) -> Applied:
    fingerprint = hash_token(json.dumps(payload, sort_keys=True, default=str))
    claimed = await db.execute(
        insert(IdempotencyKey)
        .values(id=uuid.uuid4(), user_id=user_id, key=key, scope=scope, fingerprint=fingerprint)
        .on_conflict_do_nothing(index_elements=["user_id", "key"])
        .returning(IdempotencyKey.id)
    )
    record_id = claimed.scalar_one_or_none()
    if record_id is None:
        return await _replay(db, user_id, key, scope, fingerprint)

    applied = await action()
    record = await db.get_one(IdempotencyKey, record_id)
    record.response_status = 200
    record.response_body = applied.body
    await db.commit()
    return applied


async def _replay(
    db: AsyncSession, user_id: uuid.UUID, key: str, scope: str, fingerprint: str
) -> Applied:
    stored = (
        await db.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.user_id == user_id, IdempotencyKey.key == key
            )
        )
    ).scalar_one()
    if stored.scope != scope or stored.fingerprint != fingerprint:
        raise AppError(
            "idempotency_key_reused",
            "This Idempotency-Key was already used for a different request.",
            422,
        )
    return Applied(body=cast(dict[str, Any], stored.response_body))


async def delete_old_keys(db: AsyncSession) -> int:
    result = await db.execute(
        delete(IdempotencyKey).where(IdempotencyKey.created_at < datetime.now(UTC) - KEY_RETENTION)
    )
    return cast(CursorResult[Any], result).rowcount
