from sqlalchemy import func, select

from app.core.resources import Resources
from app.models import AuditEvent, User
from tests.helpers import (
    PASSWORD,
    PHONE,
    PHONE_E164,
    ApiClient,
    RecordingOtpProvider,
    log_in,
    other_code,
    register,
)

REGISTRATION = {"phone": PHONE, "password": PASSWORD, "display_name": "Rafi"}


async def count_users(resources: Resources) -> int:
    async with resources.session_factory() as db:
        return (await db.execute(select(func.count()).select_from(User))).scalar_one()


async def test_register_verify_log_in_and_log_out(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources
) -> None:
    created = await register(client, outbox)
    assert created.status_code == 201
    assert created.json()["phone"] == PHONE_E164
    assert "password_hash" not in created.json()
    assert (await client.get("/me")).status_code == 401

    signed_in = await log_in(client)
    assert signed_in.status_code == 200
    assert signed_in.json()["csrf_token"] == await client.csrf()
    assert (await client.get("/me")).json()["display_name"] == "Rafi"

    token = client.http.cookies["qa_session"]
    assert (await client.post("/auth/logout")).status_code == 204
    assert (await client.get("/me")).status_code == 401

    client.http.cookies.set("qa_session", token, domain="api.test")
    assert (await client.get("/me")).status_code == 401

    async with resources.session_factory() as db:
        user = (await db.execute(select(User))).scalar_one()
        actions = (await db.execute(select(AuditEvent.action))).scalars().all()
    assert user.password_hash.startswith("$argon2id$")
    assert "player.registered" in actions


async def test_no_account_exists_before_the_code_is_verified(
    client: ApiClient, resources: Resources
) -> None:
    assert (await client.post("/auth/register", REGISTRATION)).status_code == 202
    assert await count_users(resources) == 0


async def test_session_cookie_flags(client: ApiClient, outbox: RecordingOtpProvider) -> None:
    await register(client, outbox)
    cookie = (await log_in(client)).headers["set-cookie"].lower()
    assert "qa_session=" in cookie
    for flag in ("httponly", "secure", "samesite=lax", "path=/"):
        assert flag in cookie
    assert "domain=" not in cookie


async def test_code_can_be_used_once(client: ApiClient, outbox: RecordingOtpProvider) -> None:
    started = await client.post("/auth/register", REGISTRATION)
    body = {"registration_id": started.json()["registration_id"], "code": outbox.last_code()}
    assert (await client.post("/auth/otp/verify", body)).status_code == 201
    assert (await client.post("/auth/otp/verify", body)).status_code == 400


async def test_wrong_codes_use_up_the_attempts(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources
) -> None:
    started = await client.post("/auth/register", REGISTRATION)
    registration_id = started.json()["registration_id"]
    code = outbox.last_code()
    for _ in range(resources.settings.otp_max_attempts):
        wrong = await client.post(
            "/auth/otp/verify",
            {"registration_id": registration_id, "code": other_code(code)},
        )
        assert wrong.json()["error"]["code"] == "invalid_code"
    late = await client.post("/auth/otp/verify", {"registration_id": registration_id, "code": code})
    assert late.status_code == 400
    assert await count_users(resources) == 0


async def test_resend_replaces_the_code(client: ApiClient, outbox: RecordingOtpProvider) -> None:
    started = await client.post("/auth/register", REGISTRATION)
    registration_id = started.json()["registration_id"]
    sent = await client.post("/auth/otp/send", {"registration_id": registration_id})
    assert sent.status_code == 204
    assert len(outbox.messages) == 2
    verified = await client.post(
        "/auth/otp/verify",
        {"registration_id": registration_id, "code": outbox.last_code()},
    )
    assert verified.status_code == 201


async def test_resend_cooldown(client: ApiClient, resources: Resources) -> None:
    resources.settings.otp_resend_cooldown_seconds = 60
    started = await client.post("/auth/register", REGISTRATION)
    again = await client.post(
        "/auth/otp/send", {"registration_id": started.json()["registration_id"]}
    )
    assert again.status_code == 429
    assert int(again.headers["retry-after"]) > 0


async def test_hourly_send_limit_per_phone(client: ApiClient, resources: Resources) -> None:
    for _ in range(resources.settings.otp_sends_per_hour):
        assert (await client.post("/auth/register", REGISTRATION)).status_code == 202
    assert (await client.post("/auth/register", REGISTRATION)).status_code == 429


async def test_existing_phone_is_not_revealed_or_changed(
    client: ApiClient,
    other_client: ApiClient,
    outbox: RecordingOtpProvider,
    resources: Resources,
) -> None:
    await register(client, outbox)
    again = await other_client.post(
        "/auth/register", {**REGISTRATION, "password": "intruder-password"}
    )
    assert again.status_code == 202
    assert set(again.json()) == {"registration_id", "expires_in"}
    assert "already have" in outbox.messages[-1][1]
    assert await count_users(resources) == 1
    assert (await log_in(client)).status_code == 200


async def test_a_second_sign_up_cannot_take_over_the_first(
    client: ApiClient, other_client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    mine = await client.post("/auth/register", REGISTRATION)
    my_code = outbox.last_code()
    await other_client.post("/auth/register", {**REGISTRATION, "password": "intruder-password"})
    verified = await client.post(
        "/auth/otp/verify",
        {"registration_id": mine.json()["registration_id"], "code": my_code},
    )
    assert verified.status_code == 201
    assert (await log_in(other_client, password="intruder-password")).status_code == 401
    assert (await log_in(client)).status_code == 200


async def test_extra_fields_cannot_set_a_role(client: ApiClient) -> None:
    response = await client.post("/auth/register", {**REGISTRATION, "role": "admin"})
    assert response.status_code == 422


async def test_invalid_phone_is_refused(client: ApiClient) -> None:
    response = await client.post("/auth/register", {**REGISTRATION, "phone": "123456"})
    assert response.json()["error"]["code"] == "invalid_phone"


async def test_validation_errors_do_not_echo_input(client: ApiClient) -> None:
    response = await client.post("/auth/register", {**REGISTRATION, "password": "short"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert 'short"' not in response.text
    assert "input" not in response.json()["error"]["details"][0]
