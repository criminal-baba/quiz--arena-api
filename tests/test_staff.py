from typing import Any

import pyotp
from fastapi import FastAPI
from sqlalchemy import select

from app.core.resources import Resources
from app.models import StaffPermission, UserRole
from tests.game_helpers import new_key, players
from tests.helpers import ADMIN_PASSWORD, ApiClient
from tests.staff_helpers import Staff, staff_member

NEW_PASSWORD = "another-password-123"


def account(username: str, role: str) -> dict[str, Any]:
    return {"username": username, "password": ADMIN_PASSWORD, "role": role}


def right(person: Staff, name: str) -> str:
    return f"/admin/staff/{person.id}/permissions/{name}"


async def grant(actor: Staff, target: Staff, name: str = "adjust_coins") -> Any:
    return await actor.client.send("PUT", right(target, name))


async def adjust(actor: Staff, phone: str, amount: int) -> Any:
    body = {"phone": phone, "amount": amount, "note": "support case"}
    return await actor.client.post("/admin/coins/adjust", body, key=new_key())


async def player_phone(app: FastAPI, resources: Resources) -> str:
    async with players(app, 1) as (player,):
        me = (await player.client.get("/me")).json()
    phone: str = me["phone"]
    return phone


async def test_only_the_super_admin_creates_admins(app: FastAPI) -> None:
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        made = await boss.client.post("/admin/staff", account("second", "admin"))
        assert (made.status_code, made.json()["role"]) == (201, "admin")
        assert made.json()["permissions"] == []
        refused = await admin.client.post("/admin/staff", account("third", "admin"))
        assert refused.status_code == 403
        helper = await admin.client.post("/admin/staff", account("helper", "moderator"))
        assert helper.status_code == 201
        blocked = await moderator.client.post("/admin/staff", account("other", "moderator"))
        assert blocked.status_code == 403
        extra = await boss.client.post("/admin/staff", account("root2", "super_admin"))
        assert extra.status_code == 422


async def test_new_staff_must_set_their_own_password(
    app: FastAPI, client: ApiClient, resources: Resources
) -> None:
    async with staff_member(app, UserRole.SUPER_ADMIN) as boss:
        await boss.client.post("/admin/staff", account("fresh", "admin"))
    login = {"username": "fresh", "password": ADMIN_PASSWORD}
    setup_token = (await client.post("/admin/auth/login", login)).json()["setup_token"]
    setup = await client.post("/admin/auth/totp/setup", {"setup_token": setup_token})
    code = pyotp.TOTP(setup.json()["secret"]).now()
    entered = await client.post(
        "/admin/auth/totp/verify", {"setup_token": setup_token, "code": code}
    )
    assert entered.json()["admin"]["must_change_password"] is True
    assert (await client.get("/admin/me")).status_code == 200
    early = await client.get("/admin/questions")
    assert early.json()["error"]["code"] == "password_change_required"

    same = {"current_password": ADMIN_PASSWORD, "new_password": ADMIN_PASSWORD}
    assert (await client.post("/admin/me/password", same)).status_code == 400
    changed = {"current_password": ADMIN_PASSWORD, "new_password": NEW_PASSWORD}
    assert (await client.post("/admin/me/password", changed)).status_code == 204
    assert (await client.get("/admin/questions")).status_code == 200


async def test_rights_are_passed_down_and_removed_together(
    app: FastAPI, resources: Resources
) -> None:
    phone = await player_phone(app, resources)
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        assert (await adjust(admin, phone, 5)).status_code == 403
        assert (await grant(admin, moderator)).status_code == 403

        assert (await grant(boss, admin)).json()["permissions"] == ["adjust_coins"]
        assert (await adjust(admin, phone, 5)).status_code == 200
        assert (await grant(admin, moderator, "delete_accounts")).status_code == 403
        assert (await grant(admin, moderator)).status_code == 200
        assert (await adjust(moderator, phone, 5)).status_code == 200

        removed = await boss.client.send("DELETE", right(admin, "adjust_coins"))
        assert removed.json()["permissions"] == []
        assert (await adjust(admin, phone, 5)).status_code == 403
        assert (await adjust(moderator, phone, 5)).status_code == 403


async def test_nobody_changes_their_own_or_a_higher_account(app: FastAPI) -> None:
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.ADMIN) as peer,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        for target in (boss, peer, admin):
            assert (await grant(admin, target)).status_code == 403
            off = await admin.client.send(
                "PATCH", f"/admin/staff/{target.id}", {"is_active": False}
            )
            assert off.status_code == 403
        assert (await grant(boss, boss)).status_code == 403
        assert (await grant(boss, moderator)).status_code == 200
        taken = await admin.client.send("DELETE", right(moderator, "adjust_coins"))
        assert taken.status_code == 403
        listed = (await admin.client.get("/admin/staff")).json()
        assert {item["role"] for item in listed} == {"admin", "moderator"}
        assert (await moderator.client.get("/admin/staff")).status_code == 403


async def test_deactivating_an_admin_ends_sessions_and_rights(
    app: FastAPI, resources: Resources
) -> None:
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        await grant(boss, admin)
        await grant(admin, moderator)
        off = await boss.client.send("PATCH", f"/admin/staff/{admin.id}", {"is_active": False})
        assert off.json()["is_active"] is False
        assert (await admin.client.get("/admin/me")).status_code == 401
        assert (await moderator.client.get("/admin/me")).json()["permissions"] == []
    async with resources.session_factory() as db:
        assert (await db.execute(select(StaffPermission))).scalars().all() == []


async def test_a_moderator_has_a_daily_coin_limit(app: FastAPI, resources: Resources) -> None:
    resources.settings.moderator_daily_coin_limit = 50
    phone = await player_phone(app, resources)
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        await grant(boss, moderator)
        assert (await adjust(moderator, phone, 40)).status_code == 200
        over = await adjust(moderator, phone, -20)
        assert over.json()["error"]["code"] == "daily_coin_limit"
        assert (await adjust(moderator, phone, -10)).status_code == 200
        assert (await adjust(boss, phone, 500)).status_code == 200


async def test_activity_log_depends_on_the_role(app: FastAPI) -> None:
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        await boss.client.post("/admin/staff", account("by_boss", "moderator"))
        await admin.client.post("/admin/staff", account("by_admin", "moderator"))

        async def actors(person: Staff) -> set[str]:
            items = (await person.client.get("/admin/audit")).json()["items"]
            return {item["actor_user_id"] for item in items}

        assert await actors(boss) == {str(boss.id), str(admin.id)}
        assert await actors(admin) == {str(admin.id)}
        assert await actors(moderator) == set()
