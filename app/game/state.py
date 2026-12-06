import json
import uuid
from dataclasses import asdict, dataclass

from redis.asyncio import Redis

STATE_TTL_SECONDS = 900
COUNTDOWN = "countdown"
QUESTION = "question"


@dataclass
class LivePhase:
    phase: str
    position: int
    at_ms: int


def heartbeat_key(round_id: uuid.UUID) -> str:
    return f"game:{round_id}:runner"


def phase_key(round_id: uuid.UUID) -> str:
    return f"game:{round_id}:phase"


def opened_key(round_id: uuid.UUID, position: int) -> str:
    return f"game:{round_id}:opened:{position}"


async def now_ms(redis: Redis) -> int:
    seconds, microseconds = await redis.time()
    return int(seconds) * 1000 + int(microseconds) // 1000


async def save_phase(redis: Redis, round_id: uuid.UUID, phase: LivePhase) -> None:
    await redis.set(phase_key(round_id), json.dumps(asdict(phase)), ex=STATE_TTL_SECONDS)


async def load_phase(redis: Redis, round_id: uuid.UUID) -> LivePhase | None:
    stored = await redis.get(phase_key(round_id))
    return LivePhase(**json.loads(stored)) if stored else None


async def mark_opened(redis: Redis, round_id: uuid.UUID, position: int, at_ms: int) -> None:
    await redis.set(opened_key(round_id, position), at_ms, ex=STATE_TTL_SECONDS)


async def opened_at(redis: Redis, round_id: uuid.UUID, position: int) -> int | None:
    stored = await redis.get(opened_key(round_id, position))
    return int(stored) if stored is not None else None
