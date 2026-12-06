import json
import uuid
from collections.abc import Iterable
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger()

Message = dict[str, Any]
RoomEvent = tuple[uuid.UUID, Message]


def channel(round_id: uuid.UUID) -> str:
    return f"game:{round_id}:events"


async def publish(redis: Redis, round_id: uuid.UUID, message: Message) -> None:
    await redis.publish(channel(round_id), json.dumps(message))


async def publish_quietly(redis: Redis, events: Iterable[RoomEvent]) -> None:
    try:
        for round_id, message in events:
            await publish(redis, round_id, message)
    except RedisError as error:
        log.error("event_publish_failed", error=type(error).__name__)
