from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import Settings
from app.core.resources import Resources
from app.main import create_app
from app.models import AuditEvent, User, UserRole
from tests.conftest import build_settings
from tests.helpers import ApiClient


@pytest.fixture
def settings() -> Settings:
    return build_settings(test_admin_enabled=True)


def deployed(environment: str, **overrides: Any) -> Settings:
    return build_settings(
        environment=environment,
        bot_check_enabled=True,
        bot_check_verify_url="https://check.test/verify",
        bot_check_secret="check-secret",
        **overrides,
    )


async def test_test_admin_is_off_by_default(migrated_database: None) -> None:
    application = create_app(build_settings())
    try:
        async with ApiClient(application) as client:
            assert (await client.post("/admin/auth/test")).status_code == 404
            assert (await client.get("/admin/me")).status_code == 401
    finally:
        await application.state.resources.close()


async def test_test_admin_signs_in_without_a_code(client: ApiClient) -> None:
    response = await client.post("/admin/auth/test")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "authenticated"
    assert body["admin"]["role"] == "super_admin"
    assert body["admin"]["username"] == "testadmin"
    me = await client.get("/admin/me")
    assert me.status_code == 200
    assert me.json()["username"] == "testadmin"


async def test_test_admin_is_reused_and_recorded(client: ApiClient, resources: Resources) -> None:
    await client.post("/admin/auth/test")
    await client.post("/admin/auth/test")
    async with resources.session_factory() as db:
        accounts = (await db.execute(select(User).where(User.username == "testadmin"))).all()
        events = (
            await db.execute(select(AuditEvent).where(AuditEvent.action == "admin.test_login"))
        ).all()
    assert len(accounts) == 1
    assert len(events) == 2


async def test_test_admin_account_cannot_use_the_password_form(client: ApiClient) -> None:
    await client.post("/admin/auth/test")
    response = await client.post(
        "/admin/auth/login", {"username": "testadmin", "password": "anything-at-all-123"}
    )
    assert response.status_code in (400, 401, 403)
    assert response.json().get("status") != "authenticated"


async def test_a_switched_off_test_admin_is_refused(
    client: ApiClient, resources: Resources
) -> None:
    await client.post("/admin/auth/test")
    async with resources.session_factory() as db:
        user = (await db.execute(select(User).where(User.username == "testadmin"))).scalar_one()
        assert user.role == UserRole.SUPER_ADMIN
        user.is_active = False
        await db.commit()
    other = await client.post("/admin/auth/test")
    assert other.status_code == 403


def test_staging_refuses_the_test_admin() -> None:
    with pytest.raises(ValidationError, match="TEST_ADMIN_ENABLED"):
        deployed("staging", test_admin_enabled=True)


def test_production_refuses_the_test_admin() -> None:
    with pytest.raises(ValidationError, match="TEST_ADMIN_ENABLED"):
        deployed("production", test_admin_enabled=True)
