from dataclasses import dataclass

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.auth.providers import ConsoleOtpProvider, OtpProvider
from app.core.botcheck import BotCheck, DisabledBotCheck, HttpBotCheck
from app.core.cache import build_redis
from app.core.config import Settings
from app.core.db import build_engine, build_session_factory
from app.core.ratelimit import RateLimiter
from app.core.security import PasswordService, SecretBox


@dataclass
class Resources:
    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    limiter: RateLimiter
    passwords: PasswordService
    secret_box: SecretBox
    otp_provider: OtpProvider
    bot_check: BotCheck
    http: httpx.AsyncClient

    @property
    def secret(self) -> str:
        return self.settings.secret_key.get_secret_value()

    async def close(self) -> None:
        await self.http.aclose()
        await self.redis.aclose()
        await self.engine.dispose()


def build_resources(
    settings: Settings,
    otp_provider: OtpProvider | None = None,
    bot_check: BotCheck | None = None,
) -> Resources:
    engine = build_engine(settings.database_url)
    redis = build_redis(settings.redis_url)
    http = httpx.AsyncClient(timeout=5.0)
    if bot_check is None:
        bot_check = (
            HttpBotCheck(
                settings.bot_check_verify_url,
                settings.bot_check_secret.get_secret_value(),
                http,
            )
            if settings.bot_check_enabled
            else DisabledBotCheck()
        )
    return Resources(
        settings=settings,
        engine=engine,
        session_factory=build_session_factory(engine),
        redis=redis,
        limiter=RateLimiter(redis),
        passwords=PasswordService(),
        secret_box=SecretBox(settings.totp_encryption_key.get_secret_value()),
        otp_provider=otp_provider or ConsoleOtpProvider(),
        bot_check=bot_check,
        http=http,
    )
