import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app.core.resources import Resources
from app.models import User, UserSession
from app.workers.tasks import purge_expired_sessions
from tests.helpers import (
    OTHER_PHONE,
    PHONE,
    ApiClient,
    RecordingOtpProvider,
    log_in,
    register,
)

NEW_PASSWORD = "a-new-password-2"


async def test_wrong_password_and_unknown_phone_look_the_same(
    client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    await register(client, outbox)
    wrong = await log_in(client, password="not-the-password")
    unknown = await log_in(client, phone=OTHER_PHONE)
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"] == unknown.json()["error"]


async def test_repeated_login_attempts_are_refused(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources
) -> None:
    await register(client, outbox)
    for _ in range(resources.settings.login_attempts_per_account_and_ip):
        assert (await log_in(client, password="not-the-password")).status_code == 401
    blocked = await log_in(client)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


async def test_parallel_guesses_share_one_limit(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources
) -> None:
    await register(client, outbox)
    responses = await asyncio.gather(
        *(log_in(client, password="not-the-password") for _ in range(12))
    )
    checked = [response for response in responses if response.status_code == 401]
    assert len(checked) == resources.settings.login_attempts_per_account_and_ip


async def test_successful_login_clears_the_count(
    client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    await register(client, outbox)
    for _ in range(3):
        for _ in range(4):
            await log_in(client, password="not-the-password")
        assert (await log_in(client)).status_code == 200


async def test_password_reset_signs_out_every_session(
    client: ApiClient, other_client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    await register(client, outbox)
    await log_in(client)
    await log_in(other_client)

    started = await client.post("/auth/password/forgot", {"phone": PHONE})
    assert started.status_code == 202
    reset = await client.post(
        "/auth/password/reset",
        {
            "reset_id": started.json()["reset_id"],
            "code": outbox.last_code(),
            "new_password": NEW_PASSWORD,
        },
    )
    assert reset.status_code == 204
    assert (await client.get("/me")).status_code == 401
    assert (await other_client.get("/me")).status_code == 401
    assert (await log_in(client)).status_code == 401
    assert (await log_in(client, password=NEW_PASSWORD)).status_code == 200


async def test_forgot_password_does_not_reveal_accounts(
    client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    response = await client.post("/auth/password/forgot", {"phone": OTHER_PHONE})
    assert response.status_code == 202
    assert set(response.json()) == {"reset_id", "expires_in"}
    assert outbox.messages == []


async def test_registration_code_cannot_reset_a_password(
    client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    started = await client.post(
        "/auth/register",
        {"phone": PHONE, "password": "player-password-1", "display_name": "Rafi"},
    )
    response = await client.post(
        "/auth/password/reset",
        {
            "reset_id": started.json()["registration_id"],
            "code": outbox.last_code(),
            "new_password": NEW_PASSWORD,
        },
    )
    assert response.status_code == 400


async def test_idle_session_stops_working_and_expired_ones_are_purged(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources
) -> None:
    await register(client, outbox)
    await log_in(client)
    idle = timedelta(seconds=resources.settings.player_session_idle_seconds + 60)
    async with resources.session_factory() as db:
        await db.execute(update(UserSession).values(last_seen_at=datetime.now(UTC) - idle))
        await db.commit()
    assert (await client.get("/me")).status_code == 401

    async with resources.session_factory() as db:
        await db.execute(
            update(UserSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
    removed = await purge_expired_sessions({"session_factory": resources.session_factory})
    assert removed == 1
    async with resources.session_factory() as db:
        left = (await db.execute(select(func.count()).select_from(UserSession))).scalar_one()
    assert left == 0


async def test_disabled_account_loses_access(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources
) -> None:
    await register(client, outbox)
    await log_in(client)
    async with resources.session_factory() as db:
        await db.execute(update(User).values(is_active=False))
        await db.commit()
    assert (await client.get("/me")).status_code == 401
    assert (await log_in(client)).status_code == 401
