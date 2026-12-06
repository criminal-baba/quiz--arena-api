from typing import Any, ClassVar

from arq.connections import RedisSettings
from arq.cron import CronJob, cron

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.monitoring import configure_monitoring
from app.core.resources import build_resources
from app.workers.tasks import purge_expired_sessions, purge_old_idempotency_keys, sweep_stale_rooms


async def startup(ctx: dict[Any, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    configure_monitoring(settings)
    resources = build_resources(settings)
    ctx["resources"] = resources
    ctx["session_factory"] = resources.session_factory


async def shutdown(ctx: dict[Any, Any]) -> None:
    await ctx["resources"].close()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        purge_expired_sessions,
        purge_old_idempotency_keys,
        sweep_stale_rooms,
    ]
    cron_jobs: ClassVar[list[CronJob]] = [
        cron(purge_expired_sessions, minute=0, run_at_startup=True),
        cron(purge_old_idempotency_keys, minute=30),
        cron(sweep_stale_rooms, second={0, 10, 20, 30, 40, 50}, run_at_startup=True),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
