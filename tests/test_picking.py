import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy import select

from app.core.resources import Resources
from app.game.runner import GameRunner
from app.models import Question, QuestionExposure, UserRole
from app.questions import eligibility, mix
from app.rooms.sweeper import cancel_round
from tests.bank_helpers import (
    build_bank,
    change_questions,
    mark_used,
    parents,
    questions_of,
)
from tests.game_helpers import Player, count_rows, new_key, open_room, players
from tests.staff_helpers import staff_member


async def fill_room(resources: Resources, seats: list[Player], size: int = 5) -> uuid.UUID:
    room_id = await open_room(resources, size)
    for player in seats:
        joined = await player.join(room_id)
        assert joined.status_code == 200, joined.text
    return room_id


@asynccontextmanager
async def full_room(app: FastAPI) -> AsyncIterator[tuple[uuid.UUID, list[Player]]]:
    async with players(app, 5) as seats:
        yield await fill_room(app.state.resources, seats), seats


async def play(resources: Resources, round_id: uuid.UUID) -> None:
    assert await GameRunner(resources).run_round(round_id) is True


async def load_all(resources: Resources) -> list[Question]:
    async with resources.session_factory() as db:
        return list((await db.execute(select(Question))).scalars())


async def test_a_game_gets_a_mix_of_categories_and_difficulty(
    app: FastAPI, resources: Resources
) -> None:
    await build_bank(resources)
    top_of = await parents(resources)
    async with full_room(app) as (room_id, _):
        chosen = await questions_of(resources, room_id)
    assert len({item.id for item in chosen}) == 15
    assert Counter(item.difficulty for item in chosen) == {"easy": 5, "medium": 7, "hard": 3}
    assert max(Counter(top_of[item.subcategory_id] for item in chosen).values()) <= 3
    assert max(Counter(item.subcategory_id for item in chosen).values()) <= 2
    assert all(item.reserved_round_id == room_id and item.used_at is None for item in chosen)


async def test_a_shown_question_never_comes_back(app: FastAPI, resources: Resources) -> None:
    await build_bank(resources)
    async with full_room(app) as (first_room, _):
        await play(resources, first_room)
    first = await questions_of(resources, first_room)
    assert all(item.used_at and item.reserved_round_id is None for item in first)
    assert await count_rows(resources, QuestionExposure) == 5 * 15

    async with full_room(app) as (second_room, _):
        second = await questions_of(resources, second_room)
    assert not {item.id for item in first} & {item.id for item in second}


async def test_a_cancelled_room_returns_unshown_questions(
    app: FastAPI, resources: Resources
) -> None:
    await build_bank(resources)
    async with full_room(app) as (room_id, _):
        held = await questions_of(resources, room_id)
        await cancel_round(resources, room_id, "admin")
    after = {item.id: item for item in await load_all(resources)}
    assert all(
        after[item.id].reserved_round_id is None and after[item.id].used_at is None for item in held
    )


async def test_rooms_filling_together_never_share_a_question(
    app: FastAPI, resources: Resources
) -> None:
    await build_bank(resources, per_level=6)
    async with players(app, 20) as seats:
        rooms = [await open_room(resources, 5), await open_room(resources, 10)]
        for player in seats[:4]:
            await player.join(rooms[0])
        for player in seats[5:14]:
            await player.join(rooms[1])
        last = await asyncio.gather(seats[4].join(rooms[0]), seats[14].join(rooms[1]))
        assert [response.status_code for response in last] == [200, 200]
    chosen = [{item.id for item in await questions_of(resources, room)} for room in rooms]
    assert len(chosen[0]) == len(chosen[1]) == 15
    assert not chosen[0] & chosen[1]


async def test_a_room_does_not_fill_without_enough_unused_questions(
    app: FastAPI, resources: Resources
) -> None:
    made = await build_bank(resources, categories=3, subcategories=1, per_level=2)
    assert len(made) == 18
    await mark_used(resources, made[:4])
    async with players(app, 1) as (player,):
        refused = await player.join(await open_room(resources, 5))
    assert refused.json()["error"]["code"] == "not_enough_questions"


async def test_important_questions_repeat_only_for_new_players(
    app: FastAPI, resources: Resources
) -> None:
    await build_bank(resources, categories=5, subcategories=2, per_level=1, kind="important")
    async with players(app, 10) as seats:
        first_room = await fill_room(resources, seats[:5])
        await play(resources, first_room)
        first = {item.id for item in await questions_of(resources, first_room)}

        newcomers = await fill_room(resources, seats[5:])
        again = {item.id for item in await questions_of(resources, newcomers)}
        assert first & again
        await cancel_round(resources, newcomers, "admin")

        mixed_room = await open_room(resources, 5)
        for player in seats[5:9]:
            await player.join(mixed_room)
        assert (await seats[0].join(mixed_room)).status_code == 200
        returning = {item.id for item in await questions_of(resources, mixed_room)}
        assert not first & returning


async def test_once_per_player_mode_reuses_for_players_who_never_saw_them(
    app: FastAPI, resources: Resources
) -> None:
    await build_bank(resources, categories=5, subcategories=1, per_level=1)
    async with (
        players(app, 10) as seats,
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
    ):
        first_room = await fill_room(resources, seats[:5])
        await play(resources, first_room)

        room_id = await open_room(resources, 5)
        refused = await seats[5].join(room_id)
        assert refused.json()["error"]["code"] == "not_enough_questions"

        changed = await boss.client.send(
            "PATCH", "/admin/settings/game", {"repeat_mode": "once_per_player"}
        )
        assert changed.status_code == 200, changed.text
        for player in seats[5:]:
            assert (await player.join(room_id)).status_code == 200
        assert len(await questions_of(resources, room_id)) == 15
        await cancel_round(resources, room_id, "admin")

        other = await open_room(resources, 5)
        for player in seats[5:9]:
            await player.join(other)
        seen_it_all = await seats[0].join(other)
        assert seen_it_all.json()["error"]["code"] == "not_enough_questions"


async def test_expired_pending_and_flagged_questions_are_held_back(
    app: FastAPI, resources: Resources
) -> None:
    made = await build_bank(resources, categories=5, subcategories=1, per_level=2)
    yesterday = eligibility.today() - timedelta(days=1)
    await change_questions(resources, made[:5], kind="current", expires_on=yesterday)
    await change_questions(resources, made[5:10], status="pending")
    async with full_room(app) as (room_id, _):
        chosen = {item.id for item in await questions_of(resources, room_id)}
    assert not chosen & set(made[:10])


async def test_admin_picks_take_their_slots(app: FastAPI, resources: Resources) -> None:
    await build_bank(resources)
    picks = await build_bank(resources, categories=2, subcategories=2, per_level=1, admin_pick=True)
    async with staff_member(app, UserRole.SUPER_ADMIN) as boss:
        await boss.client.send("PATCH", "/admin/settings/game", {"admin_pick_slots": 4})
    async with full_room(app) as (room_id, _):
        chosen = {item.id for item in await questions_of(resources, room_id)}
    assert len(chosen & set(picks)) >= 4


async def test_a_chosen_set_refuses_used_or_reserved_questions(
    app: FastAPI, resources: Resources
) -> None:
    made = [str(item) for item in await build_bank(resources, categories=5, subcategories=1)]
    await mark_used(resources, [uuid.UUID(made[0])])
    async with staff_member(app, UserRole.ADMIN) as admin:
        used = await admin.client.post("/admin/rooms", {"size": 5, "question_ids": made[:15]})
        assert used.json()["error"]["code"] == "invalid_question_set"
        first = await admin.client.post("/admin/rooms", {"size": 5, "question_ids": made[1:16]})
        assert first.status_code == 201, first.text
        taken = await admin.client.post("/admin/rooms", {"size": 5, "question_ids": made[2:17]})
        assert taken.json()["error"]["code"] == "invalid_question_set"
        path = f"/admin/rooms/{first.json()['id']}/cancel"
        await admin.client.post(path, key=new_key())
        free = await admin.client.post("/admin/rooms", {"size": 5, "question_ids": made[2:17]})
        assert free.status_code == 201, free.text


async def test_private_games_have_a_daily_limit(app: FastAPI, resources: Resources) -> None:
    await build_bank(resources)
    async with (
        players(app, 2) as (first, second),
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
    ):
        await boss.client.send("PATCH", "/admin/settings/game", {"private_games_per_day": 1})
        made = await first.client.post("/rooms/custom", {"size": 5, "winners": 1}, key=new_key())
        assert made.status_code == 201, made.text
        full = await second.client.post("/rooms/custom", {"size": 5, "winners": 1}, key=new_key())
        assert full.json()["error"]["code"] == "private_games_full"


async def test_stock_warns_for_each_category(app: FastAPI, resources: Resources) -> None:
    await build_bank(resources, categories=1, subcategories=1, per_level=15)
    empty = await build_bank(resources, categories=1, subcategories=1, per_level=1)
    await mark_used(resources, empty)
    async with (
        staff_member(app, UserRole.SUPER_ADMIN) as boss,
        staff_member(app, UserRole.MODERATOR) as moderator,
    ):
        calm = (await moderator.client.get("/admin/stock")).json()
        await boss.client.send("PATCH", "/admin/settings/game", {"low_stock_minimum": 50})
        report = (await moderator.client.get("/admin/stock")).json()
        refused = await moderator.client.send(
            "PATCH", "/admin/settings/game", {"repeat_mode": "once_per_player"}
        )
    assert refused.status_code == 403
    assert (report["unused"], report["games_left"], report["repeat_mode"]) == (45, 3, "once")
    assert report["games_with_full_mix_left"] == 2
    assert {item["unused"]: item["level"] for item in calm["categories"]} == {
        45: "ok",
        0: "empty",
    }
    assert calm["level"] == "ok"
    levels = {item["unused"]: item["level"] for item in report["categories"]}
    assert levels == {45: "low", 0: "empty"}
    assert (report["level"], report["suggest_once_per_player"]) == ("low", False)


def candidates(categories: int, per_category: int) -> list[mix.Candidate]:
    made: list[mix.Candidate] = []
    for _ in range(categories):
        category, subcategory = uuid.uuid4(), uuid.uuid4()
        made += [
            mix.Candidate(uuid.uuid4(), category, subcategory, "easy") for _ in range(per_category)
        ]
    return made


def test_the_mix_relaxes_instead_of_stopping_the_game() -> None:
    narrow = mix.choose(candidates(1, 40), 15)
    assert (len(set(narrow.ids)), narrow.relaxed) == (15, True)
    short = mix.choose(candidates(2, 5), 15)
    assert len(short.ids) == 10
