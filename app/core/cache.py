from redis.asyncio import Redis


def build_redis(redis_url: str) -> Redis:
    client: Redis = Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_timeout=5,
        socket_connect_timeout=5,
    )
    return client
