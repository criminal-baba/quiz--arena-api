import asyncio
from collections.abc import Awaitable
from typing import Any

import structlog
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.deps import ResourcesDep

router = APIRouter(tags=["health"])
log = structlog.get_logger()
CHECK_TIMEOUT_SECONDS = 3


async def _check(name: str, probe: Awaitable[Any]) -> str:
    try:
        await asyncio.wait_for(probe, CHECK_TIMEOUT_SECONDS)
    except Exception as error:
        log.error("health_check_failed", check=name, error=type(error).__name__)
        return "error"
    return "ok"


@router.get("/health")
async def health(resources: ResourcesDep) -> JSONResponse:
    async def ping_database() -> None:
        async with resources.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def ping_redis() -> None:
        await resources.redis.ping()

    database, redis = await asyncio.gather(
        _check("database", ping_database()), _check("redis", ping_redis())
    )
    healthy = database == redis == "ok"
    return JSONResponse(
        {
            "status": "ok" if healthy else "degraded",
            "checks": {"database": database, "redis": redis},
        },
        status_code=200 if healthy else 503,
    )
