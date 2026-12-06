import re
import time
import uuid

import pyotp
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from app.admin import service
from app.admin.totp import matching_step
from app.core.errors import AppError
from app.core.resources import Resources
from app.models import AuditEvent, User
from tests.helpers import (
    ADMIN_PASSWORD,
    ApiClient,
    RecordingOtpProvider,
    admin_log_in,
    enroll_admin,
    log_in,
    make_admin,
    other_code,
    register,
)

PUBLIC_ADMIN_PATHS = {
    "/admin/auth/csrf",
    "/admin/auth/login",
    "/admin/auth/totp/setup",
    "/admin/auth/totp/verify",
    "/admin/auth/logout",
}


async def allow_next_code(resources: Resources) -> None:
    async with resources.session_factory() as db:
        await db.execute(update(User).where(User.role != "player").values(totp_last_step=None))
        await db.commit()


async def test_password_alone_never_creates_an_admin_session(
    client: ApiClient, resources: Resources
) -> None:
    await make_admin(resources)
    response = await admin_log_in(client)
    assert response.json()["status"] == "totp_setup_required"
    assert "qa_admin_session" not in client.http.cookies
    assert (await client.get("/admin/me")).status_code == 401


async def test_enrolment_signs_the_admin_in(client: ApiClient, resources: Resources) -> None:
    await enroll_admin(client, resources)
    assert (await client.get("/admin/me")).json()["username"] == "boss"
    async with resources.session_factory() as db:
        user = (await db.execute(select(User))).scalar_one()
        actions = (await db.execute(select(AuditEvent.action))).scalars().all()
    assert user.totp_secret_encrypted is not None
    assert len(user.totp_secret_encrypted) > 60
    assert {"admin.created", "admin.totp_enabled", "admin.login"} <= set(actions)


async def test_enrolled_admin_needs_a_correct_unused_code(
    client: ApiClient, other_client: ApiClient, resources: Resources
) -> None:
    secret = await enroll_admin(client, resources)
    await allow_next_code(resources)

    missing = await admin_log_in(other_client)
    code = pyotp.TOTP(secret).now()
    wrong = await admin_log_in(other_client, totp_code=other_code(code))
    assert missing.status_code == wrong.status_code == 401
    assert (await other_client.get("/admin/me")).status_code == 401

    code = pyotp.TOTP(secret).now()
    assert (await admin_log_in(other_client, totp_code=code)).status_code == 200
    replayed = await admin_log_in(other_client, totp_code=code)
    assert replayed.status_code == 401


async def test_failed_admin_logins_are_audited_and_limited(
    client: ApiClient, resources: Resources
) -> None:
    await make_admin(resources)
    for _ in range(resources.settings.login_attempts_per_account_and_ip):
        response = await admin_log_in(client, password="not-the-password")
        assert response.status_code == 401
    assert (await admin_log_in(client)).status_code == 429
    async with resources.session_factory() as db:
        actions = (await db.execute(select(AuditEvent.action))).scalars().all()
    assert actions.count("admin.login_failed") == 5


async def test_enrolment_attempts_are_limited(client: ApiClient, resources: Resources) -> None:
    await make_admin(resources)
    setup_token = (await admin_log_in(client)).json()["setup_token"]
    setup = await client.post("/admin/auth/totp/setup", {"setup_token": setup_token})
    totp = pyotp.TOTP(setup.json()["secret"])
    for _ in range(service.SETUP_MAX_ATTEMPTS):
        await client.post(
            "/admin/auth/totp/verify",
            {"setup_token": setup_token, "code": other_code(totp.now())},
        )
    late = await client.post(
        "/admin/auth/totp/verify", {"setup_token": setup_token, "code": totp.now()}
    )
    assert late.json()["error"]["code"] == "setup_expired"


async def test_old_setup_token_dies_after_enrolment(
    client: ApiClient, other_client: ApiClient, resources: Resources
) -> None:
    await make_admin(resources)
    stale = (await admin_log_in(other_client)).json()["setup_token"]
    stale_setup = await other_client.post("/admin/auth/totp/setup", {"setup_token": stale})
    fresh = (await admin_log_in(client)).json()["setup_token"]
    setup = await client.post("/admin/auth/totp/setup", {"setup_token": fresh})
    await client.post(
        "/admin/auth/totp/verify",
        {"setup_token": fresh, "code": pyotp.TOTP(setup.json()["secret"]).now()},
    )
    hijack = await other_client.post(
        "/admin/auth/totp/verify",
        {"setup_token": stale, "code": pyotp.TOTP(stale_setup.json()["secret"]).now()},
    )
    assert hijack.status_code == 401


def protected_admin_routes(app: FastAPI) -> list[tuple[str, str]]:
    return [
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/admin") and path not in PUBLIC_ADMIN_PATHS
        for method in operations
    ]


async def test_players_are_refused_on_every_admin_route(
    app: FastAPI, client: ApiClient, outbox: RecordingOtpProvider
) -> None:
    await register(client, outbox)
    await log_in(client)
    routes = protected_admin_routes(app)
    assert ("GET", "/admin/me") in routes
    stolen = client.http.cookies["qa_session"]
    assert len(routes) > 12
    forged = {"Cookie": f"qa_admin_session={stolen}"}
    forged_token = (await client.http.get("/admin/auth/csrf", headers=forged)).json()
    for method, template in routes:
        path = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), template)
        plain = await client.http.request(
            method, path, headers={"X-CSRF-Token": await client.csrf(admin=True)}
        )
        renamed = await client.http.request(
            method, path, headers={**forged, "X-CSRF-Token": forged_token["csrf_token"]}
        )
        assert plain.status_code == renamed.status_code == 401, f"{method} {template}"


async def test_admin_session_is_not_a_player_session(
    client: ApiClient, resources: Resources
) -> None:
    await enroll_admin(client, resources)
    token = client.http.cookies["qa_admin_session"]
    response = await client.http.get("/me", headers={"Cookie": f"qa_session={token}"})
    assert response.status_code == 401


async def test_admin_cookie_is_strict_and_path_limited(
    client: ApiClient, resources: Resources
) -> None:
    secret = await enroll_admin(client, resources)
    await allow_next_code(resources)
    response = await admin_log_in(client, totp_code=pyotp.TOTP(secret).now())
    cookie = response.headers["set-cookie"].lower()
    for flag in ("qa_admin_session=", "httponly", "secure", "samesite=strict", "path=/admin"):
        assert flag in cookie


async def test_admin_logout_and_reset_end_sessions(client: ApiClient, resources: Resources) -> None:
    await enroll_admin(client, resources)
    assert (await client.post("/admin/auth/logout")).status_code == 204
    assert (await client.get("/admin/me")).status_code == 401

    async with resources.session_factory() as db:
        await service.reset_admin(db, resources.passwords, "boss", "another-admin-pass")
    response = await admin_log_in(client, password="another-admin-pass")
    assert response.json()["status"] == "totp_setup_required"


async def test_admin_creation_rules(resources: Resources) -> None:
    async with resources.session_factory() as db:
        with pytest.raises(AppError, match="12 to 128"):
            await service.create_super_admin(db, resources.passwords, "boss", "Boss", "short")
        await service.create_super_admin(db, resources.passwords, "Boss", "Boss", ADMIN_PASSWORD)
        with pytest.raises(AppError, match="already in use"):
            await service.create_super_admin(
                db, resources.passwords, "boss", "Boss", ADMIN_PASSWORD
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET action = 'edited'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ],
)
async def test_audit_log_is_append_only(resources: Resources, statement: str) -> None:
    await make_admin(resources)
    async with resources.session_factory() as db:
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(text(statement))


def test_totp_window_is_one_step_each_side() -> None:
    secret = pyotp.random_base32()
    now = time.time()
    current = int(now // 30)
    totp = pyotp.TOTP(secret)
    assert matching_step(secret, totp.at(current * 30), now) is not None
    assert matching_step(secret, totp.at((current - 1) * 30), now) is not None
    assert matching_step(secret, totp.at((current - 5) * 30), now) is None
