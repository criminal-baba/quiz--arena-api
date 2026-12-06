import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.core.db import build_engine
from app.core.resources import Resources
from app.main import create_app
from app.models import Base
from tests.helpers import ORIGIN, ApiClient, RecordingOtpProvider

DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/quiz_arena_test",
)
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")


def build_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "environment": "test",
        "log_level": "ERROR",
        "database_url": DATABASE_URL,
        "redis_url": REDIS_URL,
        "secret_key": "test-secret-key-that-is-long-enough-0000",
        "totp_encryption_key": Fernet.generate_key().decode(),
        "allowed_origins": [ORIGIN],
        "cookie_secure": True,
        "bot_check_enabled": False,
        "otp_resend_cooldown_seconds": 0,
        "auth_requests_per_minute_per_ip": 1000,
        "requests_per_minute_per_ip": 5000,
        "joins_per_minute_per_player": 1000,
        "countdown_seconds": 0.3,
        "question_seconds": 0.4,
        "answer_grace_ms": 100,
        "question_gap_seconds": 0.05,
        "runner_poll_seconds": 0.05,
        "runner_heartbeat_ttl_seconds": 2.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture(scope="session")
async def migrated_database() -> None:
    if not (make_url(DATABASE_URL).database or "").endswith("_test"):
        raise RuntimeError("Tests only run against a database whose name ends in _test.")
    engine = build_engine(DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(text("DROP SCHEMA public CASCADE"))
        await connection.execute(text("CREATE SCHEMA public"))
    await engine.dispose()
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", DATABASE_URL)
    await asyncio.to_thread(command.upgrade, config, "head")


@pytest.fixture
def settings() -> Settings:
    return build_settings()


@pytest.fixture
def outbox() -> RecordingOtpProvider:
    return RecordingOtpProvider()


@pytest.fixture
async def app(
    migrated_database: None, settings: Settings, outbox: RecordingOtpProvider
) -> AsyncIterator[FastAPI]:
    application = create_app(settings, otp_provider=outbox)
    resources: Resources = application.state.resources
    await resources.redis.flushdb()
    async with resources.engine.begin() as connection:
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        await connection.execute(text(f"TRUNCATE {', '.join(Base.metadata.tables)}"))
    yield application
    await resources.close()


@pytest.fixture
def resources(app: FastAPI) -> Resources:
    value: Resources = app.state.resources
    return value


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[ApiClient]:
    async with ApiClient(app) as api:
        yield api


@pytest.fixture
async def other_client(app: FastAPI) -> AsyncIterator[ApiClient]:
    async with ApiClient(app) as api:
        yield api
