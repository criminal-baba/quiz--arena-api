import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI

from app.core.resources import Resources
from app.game.runner import GameRunner
from app.models import RoundStatus, UserRole
from tests.game_helpers import (
    fill_with_bots,
    load_room,
    new_key,
    open_room,
    players,
    seed_questions,
    wait_until,
)
from tests.helpers import ApiClient
from tests.staff_helpers import Staff, staff_member


async def maintenance(person: Staff, on: bool, **extra: object) -> dict[str, object]:
    response = await person.client.send("PUT", "/admin/maintenance", {"on": on, **extra})
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


def at(minutes: int) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


def announcement(**changes: object) -> dict[str, object]:
    return {
        "title_en": "New season",
        "title_bn": "নতুন মৌসুম",
        "body_en": "A new season starts today.",
        "body_bn": "আজ নতুন মৌসুম শুরু।",
        "ends_at": at(60),
        **changes,
    }


async def test_maintenance_stops_new_games_and_refunds_waiting_rooms(
    app: FastAPI, resources: Resources, client: ApiClient
) -> None:
    await seed_questions(resources)
    async with (
        players(app, 3) as [first, second, third],
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.ADMIN) as admin,
    ):
        waiting = await open_room(resources, 5)
        await first.join(waiting)
        await second.join(waiting)
        full = await open_room(resources, 10)
        await third.join(full)
        await fill_with_bots(resources, full)

        refused = await admin.client.send("PUT", "/admin/maintenance", {"on": True})
        assert refused.status_code == 403
        half = await boss.client.send(
            "PUT", "/admin/maintenance", {"on": True, "message_en": "Back soon"}
        )
        assert half.status_code == 422

        result = await maintenance(boss, True, message_en="Back soon", message_bn="শীঘ্রই ফিরছি")
        assert (result["cancelled_rooms"], result["ready_games"], result["waiting_players"]) == (
            1,
            1,
            0,
        )
        closed = await load_room(resources, waiting)
        assert (closed.status, closed.cancel_reason) == (RoundStatus.CANCELLED, "maintenance")
        assert await first.balance() == await second.balance() == 100
        assert (await admin.client.get("/admin/maintenance")).json()["on"] is True

        notices = (await client.get("/notices")).json()
        assert notices["maintenance"] == {
            "on": True,
            "message_en": "Back soon",
            "message_bn": "শীঘ্রই ফিরছি",
        }

        replacement = await open_room(resources, 5)
        joined = await first.join(replacement)
        assert (joined.status_code, joined.json()["error"]["code"]) == (409, "maintenance")
        private = await second.client.post(
            "/rooms/custom", {"size": 5, "winners": 1}, key=new_key()
        )
        assert private.json()["error"]["code"] == "maintenance"
        bots = await admin.client.post(f"/admin/simulator/rooms/{replacement}/fill", {})
        assert bots.json()["error"]["code"] == "maintenance"
        assert await first.balance() == 100

        assert await GameRunner(resources).run_round(full)
        assert (await load_room(resources, full)).status == RoundStatus.FINISHED

        off = await maintenance(boss, False)
        assert (off["on"], off["message_en"], off["cancelled_rooms"]) == (False, None, 0)
        assert (await first.join(replacement)).status_code == 200
        assert (await client.get("/notices")).json()["maintenance"]["on"] is False


async def test_a_join_racing_the_switch_never_leaves_a_waiting_room(
    app: FastAPI, resources: Resources
) -> None:
    await seed_questions(resources)
    async with players(app, 5) as seats, staff_member(app, UserRole.SUPER_ADMIN) as boss:
        room_id = await open_room(resources, 5)
        for seat in seats[:4]:
            await seat.join(room_id)
        joined, _ = await asyncio.gather(seats[4].join(room_id), maintenance(boss, True))
        room = await load_room(resources, room_id)
        if joined.status_code == 200:
            assert room.status == RoundStatus.READY
        else:
            assert room.status == RoundStatus.CANCELLED
            assert [await seat.balance() for seat in seats] == [100] * 5


async def test_live_rooms_show_who_is_playing_and_can_be_cancelled(
    app: FastAPI, resources: Resources
) -> None:
    await seed_questions(resources)
    resources.settings.countdown_seconds = 0.1
    resources.settings.question_seconds = 1.0
    async with (
        players(app, 2) as [first, second],
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        waiting = await open_room(resources, 10)
        await first.join(waiting)
        playing = await open_room(resources, 5)
        await second.join(playing)
        await fill_with_bots(resources, playing)
        game = asyncio.create_task(GameRunner(resources).run_round(playing))

        async def asking() -> bool:
            rooms = (await admin.client.get("/admin/rooms/live")).json()
            return any((room["question_position"] or 0) >= 1 for room in rooms)

        await wait_until(asking)
        live = {room["id"]: room for room in (await admin.client.get("/admin/rooms/live")).json()}
        assert set(live) == {str(waiting), str(playing)}
        assert (live[str(waiting)]["real_players"], live[str(waiting)]["bots"]) == (1, 0)
        assert (live[str(playing)]["real_players"], live[str(playing)]["bots"]) == (1, 4)
        assert live[str(playing)]["status"] == "running"

        detail = (await admin.client.get(f"/admin/rooms/{playing}")).json()
        assert len(detail["seats"]) == 5
        assert (await moderator.client.get("/admin/rooms/live")).status_code == 403
        missing = await admin.client.get(f"/admin/rooms/{uuid.uuid4()}")
        assert missing.status_code == 404

        cancelled = await admin.client.post(f"/admin/rooms/{playing}/cancel", key=new_key())
        assert cancelled.json()["status"] == "cancelled"
        assert await game is False
        assert await second.balance() == 100


async def test_announcements_show_only_while_they_run(app: FastAPI, client: ApiClient) -> None:
    async with (
        staff_member(app, UserRole.ADMIN) as admin,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        assert (await moderator.client.get("/admin/announcements")).status_code == 403

        async def create(**changes: object) -> str:
            made = await admin.client.post("/admin/announcements", announcement(**changes))
            assert made.status_code == 201, made.text
            made_id: str = made.json()["id"]
            return made_id

        async def shown() -> list[str]:
            return [item["id"] for item in (await client.get("/notices")).json()["announcements"]]

        running = await create()
        later = await create(starts_at=at(30))
        assert await shown() == [running]
        upcoming = (await admin.client.get("/admin/announcements?status=upcoming")).json()
        assert [(item["id"], item["state"]) for item in upcoming["items"]] == [(later, "upcoming")]

        for bad in ({"ends_at": at(-5)}, {"starts_at": at(90)}):
            response = await admin.client.post("/admin/announcements", announcement(**bad))
            assert response.json()["error"]["code"] == "invalid_period"
        missing_bangla = await admin.client.post("/admin/announcements", announcement(body_bn="  "))
        assert missing_bangla.status_code == 422
        no_zone = await admin.client.post(
            "/admin/announcements", announcement(ends_at="2030-01-01T10:00:00")
        )
        assert no_zone.status_code == 422

        path = f"/admin/announcements/{running}"
        renamed = await admin.client.send("PATCH", path, {"title_en": "Season two"})
        assert renamed.json()["title_en"] == "Season two"
        ended = await admin.client.send("PATCH", path, {"ends_at": at(0)})
        assert ended.json()["state"] == "ended"
        assert await shown() == []

        removed = await admin.client.send("DELETE", f"/admin/announcements/{later}")
        assert removed.status_code == 204
        assert (await admin.client.get("/admin/announcements")).json()["total"] == 1
        log = (await admin.client.get("/admin/audit")).json()["items"]
        assert {"announcement.created", "announcement.updated", "announcement.removed"} <= {
            item["action"] for item in log
        }
