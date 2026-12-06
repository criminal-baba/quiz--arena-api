from redis.asyncio import Redis

from app.core.errors import AppError
from app.core.security import hash_token


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def hit(self, scope: str, subject: str, limit: int, window_seconds: int) -> None:
        key = self._key(scope, subject)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            pipe.ttl(key)
            count, _, ttl = await pipe.execute()
        if count > limit:
            raise AppError(
                "rate_limited",
                "Too many attempts. Try again later.",
                429,
                headers={"Retry-After": str(max(ttl, 1))},
            )

    async def forgive(self, scope: str, subject: str) -> None:
        await self.redis.decr(self._key(scope, subject))

    async def reset(self, scope: str, subject: str) -> None:
        await self.redis.delete(self._key(scope, subject))

    def _key(self, scope: str, subject: str) -> str:
        return f"rate:{scope}:{hash_token(subject)}"
