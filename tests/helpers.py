import re
from typing import Any, Self

import pyotp
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from app.admin import service as admin_service
from app.core.resources import Resources

ORIGIN = "https://app.test"
BASE_URL = "https://api.test"
PHONE = "01712345678"
PHONE_E164 = "+8801712345678"
OTHER_PHONE = "01812345678"
PASSWORD = "player-password-1"
ADMIN_PASSWORD = "admin-password-123"


class RecordingOtpProvider:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    async def send(self, phone: str, message: str) -> None:
        self.messages.append((phone, message))

    def last_code(self) -> str:
        match = re.search(r"\b[0-9]{6}\b", self.messages[-1][1])
        assert match, "the last message has no code"
        return match.group()


class ApiClient:
    def __init__(self, app: FastAPI) -> None:
        self.http = AsyncClient(
            transport=ASGITransport(app=app), base_url=BASE_URL, headers={"Origin": ORIGIN}
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.http.aclose()

    async def csrf(self, admin: bool = False) -> str:
        path = "/admin/auth/csrf" if admin else "/auth/csrf"
        response = await self.http.get(path)
        token: str = response.json()["csrf_token"]
        return token

    async def post(
        self, path: str, body: dict[str, Any] | None = None, key: str | None = None
    ) -> Response:
        return await self.send("POST", path, body, key)

    async def send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        key: str | None = None,
    ) -> Response:
        headers = {"X-CSRF-Token": await self.csrf(admin=path.startswith("/admin/"))}
        if key is not None:
            headers["Idempotency-Key"] = key
        return await self.http.request(method, path, json=body, headers=headers)

    async def get(self, path: str) -> Response:
        return await self.http.get(path)


def other_code(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


async def register(
    client: ApiClient,
    outbox: RecordingOtpProvider,
    phone: str = PHONE,
    password: str = PASSWORD,
) -> Response:
    started = await client.post(
        "/auth/register",
        {"phone": phone, "password": password, "display_name": "Rafi"},
    )
    assert started.status_code == 202, started.text
    return await client.post(
        "/auth/otp/verify",
        {"registration_id": started.json()["registration_id"], "code": outbox.last_code()},
    )


async def log_in(client: ApiClient, phone: str = PHONE, password: str = PASSWORD) -> Response:
    return await client.post("/auth/login", {"phone": phone, "password": password})


async def make_admin(resources: Resources, username: str = "boss") -> None:
    async with resources.session_factory() as db:
        await admin_service.create_super_admin(
            db, resources.passwords, username, "Boss", ADMIN_PASSWORD
        )


async def admin_log_in(
    client: ApiClient, totp_code: str | None = None, password: str = ADMIN_PASSWORD
) -> Response:
    body: dict[str, Any] = {"username": "boss", "password": password}
    if totp_code is not None:
        body["totp_code"] = totp_code
    return await client.post("/admin/auth/login", body)


async def enroll_admin(client: ApiClient, resources: Resources) -> str:
    await make_admin(resources)
    setup_token = (await admin_log_in(client)).json()["setup_token"]
    setup = await client.post("/admin/auth/totp/setup", {"setup_token": setup_token})
    secret: str = setup.json()["secret"]
    verified = await client.post(
        "/admin/auth/totp/verify",
        {"setup_token": setup_token, "code": pyotp.TOTP(secret).now()},
    )
    assert verified.status_code == 200, verified.text
    return secret
