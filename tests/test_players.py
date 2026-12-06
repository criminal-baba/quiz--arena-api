import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update

from app.core.errors import AppError
from app.core.resources import Resources
from app.game.runner import GameRunner
from app.models import Result, RoundStatus, User, UserRole
from app.rooms import service as rooms
from tests.game_helpers import (
    Player,
    fill_with_bots,
    load_room,
    new_key,
    open_room,
    players,
    seed_questions,
)
from tests.helpers import ApiClient, RecordingOtpProvider, log_in, register
from tests.staff_helpers import Staff, staff_member


async def listed(person: Staff, query: str = "") -> dict[uuid.UUID, dict[str, object]]:
    response = await person.client.get(f"/admin/players{query}")
    assert response.status_code == 200, response.text
    return {uuid.UUID(item["id"]): item for item in response.json()["items"]}


async def phone_of(resources: Resources, player_id: uuid.UUID) -> str:
    async with resources.session_factory() as db:
        phone = (await db.execute(select(User.phone).where(User.id == player_id))).scalar_one()
        assert phone
        return phone


async def deactivate(person: Staff, player: Player, **changes: object) -> dict[str, object]:
    response = await person.client.send(
        "PATCH", f"/admin/players/{player.id}", {"is_active": False, **changes}
    )
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


async def test_the_list_shows_games_wins_time_and_coins(app: FastAPI, resources: Resources) -> None:
    await seed_questions(resources)
    async with (
        players(app, 2) as seats,
        staff_member(app, UserRole.ADMIN) as admin,
    ):
        room_id = await open_room(resources, 5)
        for seat in seats:
            await seat.join(room_id)
        await fill_with_bots(resources, room_id)
        assert await GameRunner(resources).run_round(room_id)
        async with resources.session_factory() as db:
            await db.execute(
                update(Result).where(Result.user_id == seats[0].id).values(is_winner=True)
            )
            await db.execute(
                update(Result).where(Result.user_id == seats[1].id).values(is_winner=False)
            )
            await db.commit()

        found = await listed(admin)
        assert set(found) == {seat.id for seat in seats}
        winner, loser = found[seats[0].id], found[seats[1].id]
        assert (winner["games_played"], winner["wins"], winner["losses"]) == (1, 1, 0)
        assert (loser["games_played"], loser["wins"], loser["losses"]) == (1, 0, 1)
        assert (winner["coins_spent"], winner["coin_balance"]) == (10, 90)
        assert isinstance(winner["play_seconds"], int) and winner["play_seconds"] >= 5

        detail = (await admin.client.get(f"/admin/players/{seats[0].id}")).json()
        assert [game["room_id"] for game in detail["recent_games"]] == [str(room_id)]
        assert [entry["amount"] for entry in detail["coin_entries"]] == [-10, 100]


async def test_moderators_see_players_without_contact_details(
    app: FastAPI, resources: Resources
) -> None:
    async with (
        players(app, 3) as seats,
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        phone = await phone_of(resources, seats[0].id)
        assert (await listed(admin))[seats[0].id]["phone"] == phone
        hidden = (await listed(moderator))[seats[0].id]
        assert (hidden["phone"], hidden["email"]) == (None, None)
        detail = (await moderator.client.get(f"/admin/players/{seats[0].id}")).json()
        assert (detail["phone"], detail["coin_entries"]) == (None, None)

        looked_up = await admin.client.post("/admin/players/lookup", {"phone": phone})
        assert looked_up.json()["id"] == str(seats[0].id)
        refused = await moderator.client.post("/admin/players/lookup", {"phone": phone})
        assert refused.status_code == 403
        status = await moderator.client.send(
            "PATCH", f"/admin/players/{seats[0].id}", {"is_active": False}
        )
        assert status.status_code == 403


async def test_search_filter_sort_and_summary(
    app: FastAPI,
    resources: Resources,
    client: ApiClient,
    outbox: RecordingOtpProvider,
) -> None:
    await seed_questions(resources)
    async with players(app, 2) as seats, staff_member(app, UserRole.ADMIN) as admin:
        assert (await register(client, outbox)).status_code == 201
        assert (await log_in(client)).status_code == 200
        await fill_with_bots(resources, await open_room(resources, 5))

        everyone = await listed(admin, "?sort=last_active")
        assert len(everyone) == 3
        first = next(iter(everyone.values()))
        assert first["display_name"] == "Rafi"
        assert first["last_active_at"] is not None
        assert [item["display_name"] for item in (await listed(admin, "?search=RAF")).values()] == [
            "Rafi"
        ]
        assert await listed(admin, "?search=nobody") == {}

        await deactivate(admin, seats[0], reason="abuse")
        assert set(await listed(admin, "?status=deactivated")) == {seats[0].id}
        assert len(await listed(admin, "?status=active")) == 2
        summary = (await admin.client.get("/admin/players/summary")).json()
        assert summary == {
            "total": 3,
            "deactivated": 1,
            "joined_last_day": 3,
            "joined_last_7_days": 3,
            "active_last_day": 1,
            "active_last_7_days": 1,
        }


async def test_deactivating_frees_the_seat_and_signs_out(
    app: FastAPI, resources: Resources
) -> None:
    await seed_questions(resources)
    async with players(app, 2) as [leaver, stays], staff_member(app, UserRole.ADMIN) as admin:
        room_id = await open_room(resources, 5)
        await leaver.join(room_id)
        await stays.join(room_id)
        body = await deactivate(admin, leaver)
        assert (body["is_active"], body["coin_balance"]) == (False, 100)
        assert (await load_room(resources, room_id)).seats_taken == 1
        assert (await leaver.client.get("/me")).status_code == 401

        async with resources.session_factory() as db:
            with pytest.raises(AppError) as refused:
                await rooms.join_room(db, resources.settings, leaver.id, room_id)
        assert refused.value.code == "not_authenticated"

        again = await admin.client.send("PATCH", f"/admin/players/{leaver.id}", {"is_active": True})
        assert again.json()["is_active"] is True
        log = (await admin.client.get("/admin/audit")).json()["items"]
        assert {"player.deactivated", "player.activated"} <= {item["action"] for item in log}


async def test_deactivating_a_private_host_closes_the_room(
    app: FastAPI, resources: Resources
) -> None:
    await seed_questions(resources)
    async with players(app, 2) as [host, guest], staff_member(app, UserRole.ADMIN) as admin:
        made = await host.client.post("/rooms/custom", {"size": 5, "winners": 1}, key=new_key())
        room = made.json()["room"]
        await guest.client.post(f"/rooms/invites/{room['invite_code']}/join", key=new_key())
        await deactivate(admin, host)
        closed = await load_room(resources, uuid.UUID(room["id"]))
        assert (closed.status, closed.cancel_reason) == (RoundStatus.CANCELLED, "host_left")
        assert await guest.balance() == 100


async def test_a_full_room_keeps_a_deactivated_player(app: FastAPI, resources: Resources) -> None:
    await seed_questions(resources)
    async with players(app, 1) as [seat], staff_member(app, UserRole.ADMIN) as admin:
        room_id = await open_room(resources, 5)
        await seat.join(room_id)
        await fill_with_bots(resources, room_id)
        await deactivate(admin, seat)
        room = await load_room(resources, room_id)
        assert (room.status, room.seats_taken) == (RoundStatus.READY, 5)
        assert await GameRunner(resources).run_round(room_id)


async def test_coins_by_player_need_the_right(app: FastAPI, resources: Resources) -> None:
    async with (
        players(app, 1) as [seat],
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        path = f"/admin/players/{seat.id}/coins"
        change = {"amount": 200, "note": "Contest gift"}
        early = await moderator.client.post(path, change, key=new_key())
        assert early.status_code == 403

        key = new_key()
        first = await boss.client.post(path, change, key=key)
        again = await boss.client.post(path, change, key=key)
        assert first.json() == again.json() == {"user_id": str(seat.id), "balance": 300}

        await boss.client.send("PUT", f"/admin/staff/{moderator.id}/permissions/adjust_coins")
        small = await moderator.client.post(path, {**change, "amount": -100}, key=new_key())
        assert small.json()["balance"] == 200
        big = await moderator.client.post(path, {**change, "amount": 500}, key=new_key())
        assert big.json()["error"]["code"] == "daily_coin_limit"
        too_low = await boss.client.post(path, {**change, "amount": -500}, key=new_key())
        assert too_low.json()["error"]["code"] == "insufficient_coins"
        nobody = await boss.client.post(f"/admin/players/{boss.id}/coins", change, key=new_key())
        assert nobody.json()["error"]["code"] == "player_not_found"


async def test_the_coin_report_adds_up(app: FastAPI, resources: Resources) -> None:
    await seed_questions(resources)
    async with (
        players(app, 2) as [first, second],
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        room_id = await open_room(resources, 5)
        await first.join(room_id)
        await second.join(room_id)
        await second.leave(room_id)
        for amount in (50, -5):
            await boss.client.post(
                f"/admin/players/{first.id}/coins",
                {"amount": amount, "note": "Report test"},
                key=new_key(),
            )

        report = (await boss.client.get("/admin/reports/coins")).json()
        expected = {
            "signup_given": 200,
            "entry_charged": 20,
            "entry_refunded": 10,
            "staff_added": 50,
            "staff_removed": 5,
            "given": 250,
            "spent": 10,
        }
        assert report["totals"] == expected
        assert report["held_by_players"] == 200 - 10 + 50 - 5
        [day] = report["days"]
        assert {name: day[name] for name in expected} == expected
        [by_boss] = report["staff"]
        assert (by_boss["staff_id"], by_boss["added"], by_boss["removed"]) == (
            str(boss.id),
            50,
            5,
        )

        yesterday = datetime.now(UTC).date() - timedelta(days=1)
        older = await boss.client.get(f"/admin/reports/coins?until={yesterday}")
        assert (older.json()["totals"]["given"], older.json()["days"]) == (0, [])
        backwards = await boss.client.get(
            f"/admin/reports/coins?since={datetime.now(UTC).date()}&until={yesterday}"
        )
        assert backwards.json()["error"]["code"] == "invalid_period"
        assert (await moderator.client.get("/admin/reports/coins")).status_code == 403
