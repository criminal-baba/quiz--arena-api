from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from tests.conftest import build_settings
from tests.helpers import ApiClient


@pytest.fixture
def settings() -> Settings:
    return build_settings(guest_login_enabled=True)


def deployed(environment: str, **overrides: Any) -> Settings:
    return build_settings(
        environment=environment,
        bot_check_enabled=True,
        bot_check_verify_url="https://check.test/verify",
        bot_check_secret="check-secret",
        **overrides,
    )


async def test_guest_login_is_off_by_default(migrated_database: None) -> None:
    application = create_app(build_settings())
    try:
        async with ApiClient(application) as client:
            response = await client.post("/auth/guest")
            assert response.status_code == 404
            assert (await client.get("/me")).status_code == 401
    finally:
        await application.state.resources.close()


async def test_guest_is_signed_in_with_signup_coins(client: ApiClient) -> None:
    response = await client.post("/auth/guest")
    assert response.status_code == 201, response.text
    user = response.json()["user"]
    assert user["role"] == "player"
    assert user["display_name"].startswith("Guest ")
    assert user["phone"].startswith("guest-")
    assert (await client.get("/me")).json()["id"] == user["id"]
    assert (await client.get("/me/coins")).json()["balance"] == 100


async def test_each_guest_is_a_separate_player(client: ApiClient, other_client: ApiClient) -> None:
    first = (await client.post("/auth/guest")).json()["user"]
    second = (await other_client.post("/auth/guest")).json()["user"]
    assert first["id"] != second["id"]
    assert first["phone"] != second["phone"]


async def test_guest_login_needs_a_csrf_token(client: ApiClient) -> None:
    response = await client.http.post("/auth/guest")
    assert response.status_code == 403
    assert (await client.get("/me")).status_code == 401


def test_production_refuses_guest_login() -> None:
    with pytest.raises(ValidationError, match="GUEST_LOGIN_ENABLED"):
        deployed("production", guest_login_enabled=True)


def test_a_test_server_may_allow_guest_login() -> None:
    assert deployed("staging", guest_login_enabled=True).guest_login_enabled
