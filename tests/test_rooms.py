import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.core.errors import AppError
from app.core.resources import Resources
from app.game import bots
from app.models import CoinEntry, Question, Registration, Round, RoundQuestion, RoundStatus
from app.rooms.sweeper import cancel_round, sweep_rooms
from tests.conftest import build_settings
from tests.game_helpers import (
    count_rows,
    fill_with_bots,
    ledger_kinds,
    load_room,
    new_key,
    open_room,
    players,
    seed_questions,
)
from tests.helpers import ApiClient, RecordingOtpProvider, enroll_admin, log_in, register


@pytest.fixture
async def bank(resources: Resources) -> None:
    await seed_questions(resources)


async def test_sign_up_grants_coins_once(client: ApiClient, outbox: RecordingOtpProvider) -> None:
    await register(client, outbox)
    await log_in(client)
    coins = (await client.get("/me/coins")).json()
    assert coins["balance"] == 100
    assert [entry["kind"] for entry in coins["entries"]] == ["signup_grant"]


async def test_lobby_has_one_open_room_of_each_size(app: FastAPI) -> None:
    async with players(app, 1) as [player]:
        first = (await player.client.get("/rooms")).json()
        second = (await player.client.get("/rooms")).json()
    assert [room["size"] for room in first] == [5, 10, 20, 50, 100]
    assert [room["winner_places"] for room in first] == [2, 4, 8, 24, 48]
    assert {room["id"] for room in first} == {room["id"] for room in second}


async def test_join_charges_once_even_when_retried(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        key = new_key()
        first = await player.join(room_id, key)
        retried = await player.join(room_id, key)
        assert first.status_code == retried.status_code == 200, first.text
        assert first.json() == retried.json()
        assert first.json()["balance"] == 90
        assert first.json()["room"]["seats_taken"] == 1
        again = await player.join(room_id)
        assert again.json()["error"]["code"] == "already_joined"
        assert await player.balance() == 90
        assert await ledger_kinds(resources, player.id) == ["signup_grant", "entry_charge"]


async def test_idempotency_key_rules(app: FastAPI, resources: Resources, bank: None) -> None:
    five, ten = await open_room(resources, 5), await open_room(resources, 10)
    async with players(app, 1) as [player]:
        missing = await player.client.post(f"/rooms/{five}/join")
        assert missing.status_code == 422
        key = new_key()
        await player.join(five, key)
        reused = await player.join(ten, key)
        assert reused.json()["error"]["code"] == "idempotency_key_reused"


async def test_a_failed_join_can_be_retried_with_the_same_key(
    app: FastAPI, resources: Resources
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        key = new_key()
        refused = await player.join(room_id, key)
        assert refused.json()["error"]["code"] == "not_enough_questions"
        assert await player.balance() == 100
        await seed_questions(resources)
        assert (await player.join(room_id, key)).status_code == 200


async def test_join_needs_enough_coins(app: FastAPI, resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1, coins=9) as [player]:
        refused = await player.join(room_id)
        assert refused.json()["error"]["code"] == "insufficient_coins"
        assert await player.balance() == 9


async def test_twenty_players_racing_for_five_seats(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 20) as group:
        responses = await asyncio.gather(*(player.join(room_id) for player in group))
        statuses = sorted(response.status_code for response in responses)
        assert statuses == [200] * 5 + [409] * 15
        balances = [await player.balance() for player in group]
    assert sorted(balances) == [90] * 5 + [100] * 15
    room = await load_room(resources, room_id)
    assert (room.status, room.seats_taken) == (RoundStatus.READY, 5)
    assert await count_rows(resources, Registration, Registration.round_id == room_id) == 5
    charges = await count_rows(resources, CoinEntry, CoinEntry.kind == "entry_charge")
    assert charges == 5
    assert await count_rows(resources, RoundQuestion, RoundQuestion.round_id == room_id) == 15
    assert await open_room(resources, 5) != room_id


async def test_one_player_cannot_take_two_rooms_at_once(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    targets = [await open_room(resources, size) for size in (5, 10, 20, 50)]
    async with players(app, 1) as [player]:
        responses = await asyncio.gather(*(player.join(room_id) for room_id in targets))
        assert sorted(response.status_code for response in responses) == [200, 409, 409, 409]
        assert await player.balance() == 90


async def test_leaving_refunds_once(app: FastAPI, resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        key = new_key()
        left = await player.leave(room_id, key)
        retried = await player.leave(room_id, key)
        assert left.json() == retried.json()
        assert left.json()["balance"] == 100
        assert (await player.leave(room_id)).json()["error"]["code"] == "not_joined"
        assert await ledger_kinds(resources, player.id) == [
            "signup_grant",
            "entry_charge",
            "entry_refund",
        ]
        room = await load_room(resources, room_id)
        assert (room.seats_taken, room.expires_at) == (0, None)
        assert (await player.join(room_id)).status_code == 200


async def test_nobody_leaves_a_full_room(app: FastAPI, resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        await fill_with_bots(resources, room_id)
        refused = await player.leave(room_id)
        assert refused.json()["error"]["code"] == "room_locked"
        assert await player.balance() == 90


async def test_cancelling_refunds_each_player_once(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 10)
    async with players(app, 3) as group:
        for player in group:
            await player.join(room_id)
        results = await asyncio.gather(
            *(cancel_round(resources, room_id, "admin") for _ in range(5))
        )
        assert sum(results) == 1
        assert [await player.balance() for player in group] == [100, 100, 100]
    refunds = await count_rows(resources, CoinEntry, CoinEntry.kind == "entry_refund")
    assert refunds == 3


async def test_admin_cancel(
    app: FastAPI, client: ApiClient, resources: Resources, bank: None
) -> None:
    await enroll_admin(client, resources)
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        key = new_key()
        path = f"/admin/rooms/{room_id}/cancel"
        first = await client.post(path, key=key)
        retried = await client.post(path, key=key)
        assert first.status_code == retried.status_code == 200, first.text
        assert first.json()["cancel_reason"] == "admin"
        assert (await client.post(path, key=new_key())).status_code == 409
        assert await player.balance() == 100
        history = (await player.client.get("/me/history")).json()["items"]
        assert (history[0]["status"], history[0]["cancel_reason"]) == ("cancelled", "admin")


async def test_unfilled_room_expires_and_refunds(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 2) as [early, late]:
        await early.join(room_id)
        room = await load_room(resources, room_id)
        assert room.expires_at is not None
        remaining = (room.expires_at - datetime.now(UTC)).total_seconds()
        assert 590 < remaining <= 600
        assert await sweep_rooms(resources) == 0

        async with resources.session_factory() as db:
            past = datetime.now(UTC) - timedelta(seconds=1)
            await db.execute(update(Round).where(Round.id == room_id).values(expires_at=past))
            await db.commit()
        assert (await late.join(room_id)).json()["error"]["code"] == "room_not_open"
        assert await sweep_rooms(resources) == 1
        assert await sweep_rooms(resources) == 0
        assert await early.balance() == 100
    room = await load_room(resources, room_id)
    assert (room.status, room.cancel_reason) == (RoundStatus.CANCELLED, "not_filled")
    assert await open_room(resources, 5) != room_id


async def test_full_room_that_never_starts_is_refunded(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        await fill_with_bots(resources, room_id)
        async with resources.session_factory() as db:
            long_ago = datetime.now(UTC) - timedelta(hours=1)
            await db.execute(update(Round).where(Round.id == room_id).values(filled_at=long_ago))
            await db.commit()
        assert await sweep_rooms(resources) == 1
        assert await player.balance() == 100
    assert (await load_room(resources, room_id)).cancel_reason == "game_not_started"


async def test_every_balance_matches_its_ledger(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 10)
    async with players(app, 4) as group:
        await asyncio.gather(*(player.join(room_id) for player in group))
        await group[0].leave(room_id)
        await cancel_round(resources, room_id, "admin")
        async with resources.session_factory() as db:
            rows = await db.execute(
                select(CoinEntry.user_id, func.sum(CoinEntry.amount)).group_by(CoinEntry.user_id)
            )
            sums = {user_id: total for user_id, total in rows}
        for player in group:
            assert await player.balance() == sums[player.id] == 100


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE coin_ledger SET amount = 1000",
        "DELETE FROM coin_ledger",
        "TRUNCATE coin_ledger",
    ],
)
async def test_coin_ledger_is_append_only(
    app: FastAPI, resources: Resources, statement: str
) -> None:
    async with players(app, 1), resources.session_factory() as db:
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(text(statement))


async def test_admin_coin_adjustment(
    client: ApiClient, outbox: RecordingOtpProvider, resources: Resources, other_client: ApiClient
) -> None:
    await register(other_client, outbox)
    await log_in(other_client)
    await enroll_admin(client, resources)
    body = {"phone": "01712345678", "amount": 50, "note": "Contest correction"}
    key = new_key()
    first = await client.post("/admin/coins/adjust", body, key=key)
    retried = await client.post("/admin/coins/adjust", body, key=key)
    assert first.json() == retried.json()
    assert first.json()["balance"] == 150
    changed = await client.post("/admin/coins/adjust", {**body, "amount": 60}, key=key)
    assert changed.json()["error"]["code"] == "idempotency_key_reused"
    too_much = await client.post("/admin/coins/adjust", {**body, "amount": -151}, key=new_key())
    assert too_much.json()["error"]["code"] == "insufficient_coins"
    assert (await other_client.get("/me/coins")).json()["balance"] == 150
    audit = (await client.get("/admin/audit?limit=100")).json()
    assert [item["action"] for item in audit["items"]].count("coins.adjusted") == 1


async def test_admin_chosen_question_set_is_used(
    app: FastAPI, client: ApiClient, resources: Resources, bank: None
) -> None:
    await enroll_admin(client, resources)
    async with resources.session_factory() as db:
        ids = [str(value) for value in (await db.execute(select(Question.id))).scalars()]
    repeated = await client.post("/admin/rooms", {"size": 5, "question_ids": [ids[0]] * 15})
    assert repeated.json()["error"]["code"] == "invalid_question_set"

    created = await client.post("/admin/rooms", {"size": 5, "question_ids": ids[:15]})
    assert created.status_code == 201, created.text
    room_id = uuid.UUID(created.json()["id"])
    replaced = await client.send(
        "PUT", f"/admin/rooms/{room_id}/questions", {"question_ids": ids[15:30]}
    )
    assert replaced.json()["questions_locked"] is True

    filled = await client.post(f"/admin/simulator/rooms/{room_id}/fill", {})
    assert filled.json()["bots_added"] == 5, filled.text
    assert filled.json()["room"]["status"] == "ready"
    async with resources.session_factory() as db:
        query = (
            select(RoundQuestion.question_id)
            .where(RoundQuestion.round_id == room_id)
            .order_by(RoundQuestion.position)
        )
        used = [str(value) for value in (await db.execute(query)).scalars()]
    assert used == ids[15:30]


async def test_shuffled_options_keep_the_right_answer(resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    await fill_with_bots(resources, room_id)
    async with resources.session_factory() as db:
        rows = await db.execute(
            select(RoundQuestion, Question)
            .join(Question, Question.id == RoundQuestion.question_id)
            .where(RoundQuestion.round_id == room_id)
        )
        pairs = list(rows)
    assert len(pairs) == 15
    for copy, original in pairs:
        for language in ("en", "bn"):
            shown = getattr(copy, f"options_{language}")
            source = getattr(original, f"options_{language}")
            assert shown[copy.correct_index] == source[original.correct_index]
            assert sorted(shown) == sorted(source)


async def test_player_room_replies_have_no_answer_key(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        joined = await player.join(room_id)
        await fill_with_bots(resources, room_id)
        replies = [
            joined,
            await player.client.get("/rooms"),
            await player.client.get(f"/rooms/{room_id}"),
            await player.client.get("/me/history"),
            await player.client.get(f"/rooms/{room_id}/review"),
            await player.client.get(f"/rooms/{room_id}/results"),
        ]
    assert all("correct" not in reply.text for reply in replies)
    assert [reply.status_code for reply in replies[-2:]] == [409, 409]


async def test_bots_are_refused_in_production(resources: Resources) -> None:
    production = build_settings().model_copy(update={"environment": "production"})
    with pytest.raises(AppError, match="not allowed in production"):
        bots.require_simulator(production)


async def test_coin_history_names_the_room_size(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 10)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        entries = (await player.client.get("/me/coins")).json()["entries"]
    assert [(entry["kind"], entry["room_size"]) for entry in entries] == [
        ("entry_charge", 10),
        ("signup_grant", None),
    ]


async def test_local_command_fills_only_rooms_with_a_player(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    five, ten = await open_room(resources, 5), await open_room(resources, 10)
    assert await bots.fill_waiting_rooms(resources) == (0, 0)
    async with players(app, 1) as [player]:
        await player.join(five)
        assert await bots.fill_waiting_rooms(resources) == (1, 4)
    assert (await load_room(resources, five)).status == RoundStatus.READY
    assert (await load_room(resources, ten)).seats_taken == 0
