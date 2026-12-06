from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.core.botcheck import HttpBotCheck
from app.core.errors import AppError
from app.core.resources import Resources
from app.main import create_app
from tests.conftest import build_settings
from tests.helpers import (
    PASSWORD,
    PHONE,
    ApiClient,
    RecordingOtpProvider,
    log_in,
    register,
)

LOGIN = {"phone": PHONE, "password": PASSWORD}


async def test_missing_and_wrong_csrf_tokens_are_refused(client: ApiClient) -> None:
    await client.csrf()
    missing = await client.http.post("/auth/login", json=LOGIN)
    wrong = await client.http.post("/auth/login", json=LOGIN, headers={"X-CSRF-Token": "x"})
    assert missing.status_code == wrong.status_code == 403
    assert missing.json()["error"]["code"] == "csrf_failed"


async def test_a_token_from_another_browser_is_refused(
    client: ApiClient, other_client: ApiClient
) -> None:
    await client.csrf()
    foreign = await other_client.csrf()
    response = await client.http.post("/auth/login", json=LOGIN, headers={"X-CSRF-Token": foreign})
    assert response.status_code == 403


async def test_signing_in_replaces_the_csrf_token(
    client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    await register(client, outbox)
    before = await client.csrf()
    await log_in(client)
    stale = await client.http.post("/auth/logout", headers={"X-CSRF-Token": before})
    assert stale.status_code == 403
    assert (await client.get("/me")).status_code == 200


async def test_admin_routes_need_an_admin_csrf_token(client: ApiClient) -> None:
    player_token = await client.csrf()
    await client.csrf(admin=True)
    response = await client.http.post(
        "/admin/auth/login",
        json={"username": "boss", "password": "whatever-password"},
        headers={"X-CSRF-Token": player_token},
    )
    assert response.status_code == 403


async def test_unknown_origin_is_refused(client: ApiClient) -> None:
    token = await client.csrf()
    response = await client.http.post(
        "/auth/login",
        json=LOGIN,
        headers={"X-CSRF-Token": token, "Origin": "https://evil.test"},
    )
    assert response.json()["error"]["code"] == "origin_not_allowed"


async def test_cors_allows_only_listed_origins(client: ApiClient) -> None:
    preflight = {"Access-Control-Request-Method": "POST"}
    allowed = await client.http.options("/auth/login", headers=preflight)
    refused = await client.http.options(
        "/auth/login", headers={**preflight, "Origin": "https://evil.test"}
    )
    assert allowed.headers["access-control-allow-origin"] == "https://app.test"
    assert "access-control-allow-origin" not in refused.headers


async def test_global_rate_limit_skips_health(client: ApiClient, resources: Resources) -> None:
    resources.settings.requests_per_minute_per_ip = 3
    statuses = [(await client.get("/auth/csrf")).status_code for _ in range(5)]
    assert statuses == [200, 200, 200, 429, 429]
    assert (await client.get("/health")).status_code == 200


async def test_auth_rate_limit(client: ApiClient, resources: Resources) -> None:
    resources.settings.auth_requests_per_minute_per_ip = 2
    statuses = [(await client.get("/auth/csrf")).status_code for _ in range(3)]
    assert statuses == [200, 200, 429]


async def test_standard_error_format_and_headers(client: ApiClient) -> None:
    response = await client.get("/nope")
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert body["request_id"] == response.headers["x-request-id"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


async def test_health_reports_both_services(client: ApiClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}


async def test_unreachable_redis(migrated_database: None) -> None:
    broken: FastAPI = create_app(build_settings(redis_url="redis://127.0.0.1:1/0"))
    async with ApiClient(broken) as client:
        health = await client.get("/health")
        request = await client.get("/auth/csrf")
    await broken.state.resources.close()
    assert health.status_code == 503
    assert health.json()["checks"] == {"database": "ok", "redis": "error"}
    assert request.status_code == 503
    assert request.json()["error"]["code"] == "service_unavailable"


class RefusingBotCheck:
    async def verify(self, token: str | None, ip_address: str | None) -> None:
        raise AppError("bot_check_failed", "The bot check did not pass.", 400)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/auth/register", {**LOGIN, "display_name": "Rafi"}),
        ("/auth/login", LOGIN),
        ("/auth/password/forgot", {"phone": PHONE}),
        ("/admin/auth/login", {"username": "boss", "password": PASSWORD}),
    ],
)
async def test_bot_check_guards_public_forms(
    migrated_database: None, path: str, body: dict[str, str]
) -> None:
    outbox = RecordingOtpProvider()
    guarded = create_app(build_settings(), otp_provider=outbox, bot_check=RefusingBotCheck())
    await guarded.state.resources.redis.flushdb()
    async with ApiClient(guarded) as client:
        response = await client.post(path, body)
    await guarded.state.resources.close()
    assert response.json()["error"]["code"] == "bot_check_failed"
    assert outbox.messages == []


def bot_check_with(handler: httpx.MockTransport) -> HttpBotCheck:
    return HttpBotCheck(
        "https://bot-check.test/verify", "shh", httpx.AsyncClient(transport=handler)
    )


async def test_http_bot_check_sends_the_secret_and_token() -> None:
    seen: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(parse_qs(request.content.decode()))
        return httpx.Response(200, json={"success": True})

    await bot_check_with(httpx.MockTransport(handler)).verify("token-1", "203.0.113.9")
    assert seen == {"secret": ["shh"], "response": ["token-1"], "remoteip": ["203.0.113.9"]}


@pytest.mark.parametrize(
    ("reply", "token", "code"),
    [
        (httpx.Response(200, json={"success": False}), "token", "bot_check_failed"),
        (httpx.Response(200, json={"success": True}), None, "bot_check_failed"),
        (httpx.Response(500), "token", "bot_check_unavailable"),
        (httpx.Response(200, text="not json"), "token", "bot_check_unavailable"),
    ],
)
async def test_http_bot_check_fails_closed(
    reply: httpx.Response, token: str | None, code: str
) -> None:
    check = bot_check_with(httpx.MockTransport(lambda _: reply))
    with pytest.raises(AppError) as caught:
        await check.verify(token, None)
    assert caught.value.code == code


DEPLOYED = {
    "environment": "staging",
    "allowed_origins": ["https://app.example.com"],
    "bot_check_enabled": True,
    "bot_check_verify_url": "https://bot-check.example.com/verify",
    "bot_check_secret": "secret",
}


def test_safe_staging_settings_load() -> None:
    assert build_settings(**DEPLOYED).is_deployed


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"cookie_secure": False}, "COOKIE_SECURE"),
        ({"bot_check_enabled": False}, "BOT_CHECK_ENABLED"),
        ({"bot_check_secret": ""}, "BOT_CHECK_SECRET"),
        ({"allowed_origins": []}, "ALLOWED_ORIGINS"),
        ({"allowed_origins": ["http://app.example.com"]}, "https"),
        ({"allowed_origins": ["*"]}, "wildcard"),
        ({"environment": "production"}, "console OTP"),
        ({"secret_key": "short"}, "SECRET_KEY"),
        ({"totp_encryption_key": "not-a-key"}, "TOTP_ENCRYPTION_KEY"),
    ],
)
def test_unsafe_settings_are_refused(change: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        build_settings(**{**DEPLOYED, **change})


def test_origins_can_come_from_a_comma_list() -> None:
    settings = build_settings(allowed_origins="https://a.test/, https://b.test")
    assert settings.allowed_origins == ["https://a.test", "https://b.test"]
