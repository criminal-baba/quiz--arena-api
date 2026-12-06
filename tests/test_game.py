import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.auth.sessions import revoke_user_sessions
from app.core.resources import Resources
from app.game.answers import AnswerOutcome, record_answer
from app.game.runner import GameRunner
from app.game.state import heartbeat_key, mark_opened, now_ms
from app.models import Answer, CoinEntry, Result, Round, RoundStatus
from app.rooms.rules import ROOM_SIZES, WINNER_PLACES
from app.rooms.sweeper import cancel_round, sweep_rooms
from app.scoring.ranking import GivenAnswer, Player, Standing, rank_players
from tests.game_helpers import (
    count_rows,
    fill_with_bots,
    game_socket,
    load_room,
    next_message,
    open_room,
    players,
    read_until,
    seed_questions,
    send_answer,
    serve,
    wait_until,
)


@pytest.fixture
async def bank(resources: Resources) -> None:
    await seed_questions(resources)


@pytest.fixture
def roomy_window(resources: Resources) -> int:
    resources.settings.question_seconds = 1.2
    resources.settings.answer_grace_ms = 300
    return 1200


@pytest.fixture
async def address(app: FastAPI) -> AsyncIterator[str]:
    async with serve(app) as url:
        yield url


def contender(order: int, *answers: tuple[bool, int]) -> Player:
    return Player(
        uuid.UUID(int=1000 + order),
        uuid.UUID(int=order),
        [GivenAnswer(correct, elapsed) for correct, elapsed in answers],
    )


def ranked(contenders: list[Player], winner_places: int) -> list[Standing]:
    return rank_players(
        contenders,
        room_id=uuid.UUID(int=9),
        winner_places=winner_places,
        window_ms=5000,
        seed=bytes(32),
    ).standings


def test_ranking_uses_points_then_correct_answers_then_time() -> None:
    right, wrong = (True, 100), (False, 100)
    entrants = [
        contender(1, (True, 4000), (True, 4000)),
        contender(2, right, right, right, *[wrong] * 5),
        contender(3, right),
        contender(4, (True, 900)),
        contender(5, right, right, *[wrong] * 3),
        contender(6, right, *[wrong] * 5),
        contender(7),
    ]
    standings = ranked(entrants[::-1], 2)
    assert [standing.user_id.int for standing in standings] == [1, 2, 3, 4, 5, 6, 7]
    assert [standing.rank for standing in standings] == [1, 2, 3, 4, 5, 6, 7]
    assert [standing.score for standing in standings] == [20, 10, 10, 10, 8, -10, 0]
    assert [standing.wrong_count for standing in standings] == [0, 5, 0, 0, 3, 5, 0]
    assert [standing.is_winner for standing in standings] == [True, True] + [False] * 5
    assert not any(standing.decided_by_draw for standing in standings)
    assert standings[0].total_time_ms == 8000 + 13 * 5000
    assert standings[6].total_time_ms == 15 * 5000


def test_exact_ties_are_settled_by_the_draw() -> None:
    entrants = [contender(number, (True, 1000)) for number in range(1, 6)]
    standings = ranked(entrants, 2)
    assert all(standing.decided_by_draw for standing in standings)
    numbers = [standing.draw_number for standing in standings]
    assert numbers == sorted(numbers)
    assert ranked(entrants[::-1], 2) == standings


def test_nobody_wins_without_a_correct_answer() -> None:
    standings = ranked([contender(number) for number in range(1, 11)], 4)
    assert not any(standing.is_winner for standing in standings)
    assert [standing.rank for standing in standings] == list(range(1, 11))
    assert all(standing.score == 0 for standing in standings)


@pytest.mark.parametrize("size", ROOM_SIZES)
def test_winner_places_for_each_size(size: int) -> None:
    entrants = [contender(number, (True, 1000 + number)) for number in range(1, size + 1)]
    standings = ranked(entrants, WINNER_PLACES[size])
    assert sum(standing.is_winner for standing in standings) == WINNER_PLACES[size]
    assert [standing.user_id.int for standing in standings] == list(range(1, size + 1))


async def force_running(resources: Resources, room_id: uuid.UUID) -> None:
    async with resources.session_factory() as db:
        await db.execute(
            update(Round)
            .where(Round.id == room_id)
            .values(status=RoundStatus.RUNNING, started_at=datetime.now(UTC))
        )
        await db.commit()


async def test_answer_window(app: FastAPI, resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 2) as [player, outsider]:
        await player.join(room_id)
        await fill_with_bots(resources, room_id)
        opened = 1_000_000

        async def give(position: int, at: int, who: uuid.UUID = player.id) -> AnswerOutcome:
            return await record_answer(resources, room_id, who, position, 0, at)

        assert await give(1, opened) is AnswerOutcome.CLOSED
        await force_running(resources, room_id)
        assert await give(1, opened) is AnswerOutcome.EARLY
        for position in (1, 2, 3, 4):
            await mark_opened(resources.redis, room_id, position, opened)
        assert await give(1, opened - 1) is AnswerOutcome.EARLY
        assert await give(1, opened + 200, outsider.id) is AnswerOutcome.CLOSED
        assert await give(1, opened + 200) is AnswerOutcome.ACCEPTED
        assert await give(1, opened + 210) is AnswerOutcome.DUPLICATE
        assert await give(2, opened + 500) is AnswerOutcome.ACCEPTED
        assert await give(3, opened + 501) is AnswerOutcome.LATE

        results = await asyncio.gather(*(give(4, opened + 100) for _ in range(8)))
        assert sorted(results).count(AnswerOutcome.ACCEPTED) == 1
        assert results.count(AnswerOutcome.DUPLICATE) == 7

    async with resources.session_factory() as db:
        query = select(Answer.position, Answer.elapsed_ms).order_by(Answer.position)
        stored = [tuple(row) for row in await db.execute(query)]
    assert stored == [(1, 200), (2, 400), (4, 100)]


async def test_a_full_game_over_the_websocket(
    app: FastAPI, resources: Resources, bank: None, address: str, roomy_window: int
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 2) as [player, outsider]:
        await player.join(room_id)
        seen: list[dict[str, Any]] = []
        async with game_socket(address, room_id, player.token) as socket:
            state = await next_message(socket)
            assert (state["type"], state["room"]["status"]) == ("state", "open")
            await fill_with_bots(resources, room_id)
            runner = asyncio.create_task(GameRunner(resources).run_round(room_id))

            early_checked = False
            positions: list[int] = []
            outcomes: list[tuple[int, bool, str | None]] = []
            while True:
                message = await next_message(socket)
                seen.append(message)
                if message["type"] == "question":
                    position = message["position"]
                    positions.append(position)
                    if not early_checked:
                        await send_answer(socket, position + 1, 0)
                        early_checked = True
                    await send_answer(socket, position, 0)
                    await send_answer(socket, position, 1)
                    if position == 2:
                        await socket.send('{"type": "answer", "position": 99, "choice": 9}')
                        await socket.send('{"type": "ping"}')
                    assert (await player.client.get(f"/rooms/{room_id}/review")).status_code == 409
                elif message["type"] == "answer_result":
                    outcomes.append((message["position"], message["accepted"], message["reason"]))
                elif message["type"] == "finished":
                    break
            assert await runner is True

        assert positions == list(range(1, 16))
        assert (2, False, "early") in outcomes
        assert sum(accepted for _, accepted, _ in outcomes) == 15
        assert sum(reason == "duplicate" for _, _, reason in outcomes) == 15
        assert {"error", "pong", "countdown"} <= {message["type"] for message in seen}
        assert "correct" not in json.dumps(seen)

        results = (await player.client.get(f"/rooms/{room_id}/results")).json()
        rows = results["results"]
        assert [row["rank"] for row in rows] == [1, 2, 3, 4, 5]
        assert sum(row["is_winner"] for row in rows) == min(
            2, sum(row["correct_count"] > 0 for row in rows)
        )
        assert sum(row["is_bot"] for row in rows) == 4
        [mine] = [row for row in rows if row["is_you"]]
        assert mine["wrong_count"] == 15 - mine["correct_count"]
        assert mine["score"] == mine["correct_count"] * 10 - mine["wrong_count"] * 4

        review = (await player.client.get(f"/rooms/{room_id}/review")).json()["questions"]
        assert len(review) == 15
        assert all(item["your_choice"] == 0 for item in review)
        assert mine["correct_count"] == sum(item["correct_index"] == 0 for item in review)

        history = (await player.client.get("/me/history")).json()["items"]
        assert (history[0]["status"], history[0]["rank"]) == ("finished", mine["rank"])
        assert (await outsider.client.get(f"/rooms/{room_id}/results")).status_code == 404
        assert (await outsider.client.get(f"/rooms/{room_id}/review")).status_code == 404

        async with game_socket(address, room_id, player.token) as again:
            assert (await next_message(again))["room"]["status"] == "finished"
            assert (await next_message(again))["type"] == "finished"


async def close_code(address: str, room_id: uuid.UUID, token: str | None) -> int | None:
    async with game_socket(address, room_id, token) as socket:
        with pytest.raises(ConnectionClosed):
            await next_message(socket)
        return socket.close_code


async def test_websocket_access(
    app: FastAPI, resources: Resources, bank: None, address: str
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 2) as [member, outsider]:
        await member.join(room_id)
        assert await close_code(address, room_id, None) == 4401
        assert await close_code(address, room_id, "not-a-session") == 4401
        assert await close_code(address, room_id, outsider.token) == 4403
        assert await close_code(address, uuid.uuid4(), member.token) == 4403
        with pytest.raises(InvalidStatus) as refused:
            async with game_socket(address, room_id, member.token, "https://evil.test"):
                pass
        assert refused.value.response.status_code == 403


async def test_leaving_stops_the_live_feed(
    app: FastAPI, resources: Resources, bank: None, address: str
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [leaver]:
        await leaver.join(room_id)
        async with game_socket(address, room_id, leaver.token) as socket:
            await next_message(socket)
            await leaver.leave(room_id)
            await fill_with_bots(resources, room_id)
            runner = asyncio.create_task(GameRunner(resources).run_round(room_id))
            seen: list[dict[str, Any]] = []
            with pytest.raises(ConnectionClosed):
                while True:
                    seen.append(await next_message(socket))
            assert socket.close_code == 4403
        assert not {"countdown", "question"} & {message["type"] for message in seen}
        await cancel_round(resources, room_id, "admin")
        await runner


async def test_signing_out_stops_answers(
    app: FastAPI, resources: Resources, bank: None, address: str
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        async with game_socket(address, room_id, player.token) as socket:
            await next_message(socket)
            async with resources.session_factory() as db:
                await revoke_user_sessions(db, player.id)
                await db.commit()
            await send_answer(socket, 1, 0)
            with pytest.raises(ConnectionClosed):
                await next_message(socket)
            assert socket.close_code == 4401


async def test_reconnecting_during_a_game(
    app: FastAPI, resources: Resources, bank: None, address: str, roomy_window: int
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 1) as [player]:
        await player.join(room_id)
        await fill_with_bots(resources, room_id)
        runner = asyncio.create_task(GameRunner(resources).run_round(room_id))
        async with game_socket(address, room_id, player.token) as socket:
            first = await next_message(socket)
            question = first["question"] or await read_until(socket, "question")
            await send_answer(socket, question["position"], 2)
            assert (await read_until(socket, "answer_result"))["accepted"]
        async with game_socket(address, room_id, player.token) as again:
            state = await next_message(again)
            assert state["room"]["status"] == "running"
            assert state["answered_positions"] == [question["position"]]
            if state["question"]:
                assert 0 < state["question"]["remaining_ms"] <= roomy_window
            await read_until(again, "finished")
        assert await runner is True
        assert await player.balance() == 90
        review = (await player.client.get(f"/rooms/{room_id}/review")).json()["questions"]
        assert sum(item["your_choice"] is not None for item in review) == 1


@pytest.mark.parametrize("size", ROOM_SIZES)
async def test_bot_games_finish_for_every_size(
    resources: Resources, bank: None, size: int, roomy_window: int
) -> None:
    room_id = await open_room(resources, size)
    assert await fill_with_bots(resources, room_id) == size
    assert await GameRunner(resources).run_round(room_id) is True
    async with resources.session_factory() as db:
        query = select(Result).where(Result.round_id == room_id).order_by(Result.rank)
        results = list((await db.execute(query)).scalars())
    assert [result.rank for result in results] == list(range(1, size + 1))
    able = sum(result.correct_count > 0 for result in results)
    assert sum(result.is_winner for result in results) == min(WINNER_PLACES[size], able)
    assert all(result.correct_count > 0 for result in results if result.is_winner)
    for result in results:
        assert result.wrong_count is not None
        assert result.score == result.correct_count * 10 - result.wrong_count * 4
    order = [
        (result.correct_count == 0, -result.score, -result.correct_count, result.total_time_ms)
        for result in results
    ]
    assert order == sorted(order)
    answered = await count_rows(resources, Answer, Answer.round_id == room_id)
    assert answered > size * 15 * 0.7


async def start_game(resources: Resources, room_id: uuid.UUID) -> asyncio.Task[bool]:
    task = asyncio.create_task(GameRunner(resources).run_round(room_id))

    async def first_question() -> bool:
        return bool(await resources.redis.exists(f"game:{room_id}:opened:1"))

    await wait_until(first_question)
    return task


async def refund_count(resources: Resources) -> int:
    return await count_rows(resources, CoinEntry, CoinEntry.kind == "entry_refund")


async def assert_interrupted(
    resources: Resources, room_id: uuid.UUID, reason: str = "game_interrupted"
) -> None:
    room = await load_room(resources, room_id)
    assert (room.status, room.cancel_reason) == (RoundStatus.CANCELLED, reason)
    assert await refund_count(resources) == 2
    assert await count_rows(resources, Result, Result.round_id == room_id) == 0
    assert await sweep_rooms(resources) == 0
    assert await refund_count(resources) == 2


@pytest.mark.parametrize("failure", ["admin_cancel", "runner_stopped", "heartbeat_lost"])
async def test_an_interrupted_game_refunds_once(
    app: FastAPI, resources: Resources, bank: None, failure: str
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 2) as group:
        for player in group:
            await player.join(room_id)
        await fill_with_bots(resources, room_id)
        task = await start_game(resources, room_id)
        if failure == "admin_cancel":
            await cancel_round(resources, room_id, "admin")
            assert await task is False
        elif failure == "runner_stopped":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await resources.redis.delete(heartbeat_key(room_id))
            assert await task is False
        reason = "admin" if failure == "admin_cancel" else "game_interrupted"
        await assert_interrupted(resources, room_id, reason)
        assert [await player.balance() for player in group] == [100, 100]


async def test_sweeper_recovers_a_dead_runner(
    app: FastAPI, resources: Resources, bank: None
) -> None:
    room_id = await open_room(resources, 5)
    async with players(app, 2) as group:
        for player in group:
            await player.join(room_id)
        await fill_with_bots(resources, room_id)
        await force_running(resources, room_id)
        await resources.redis.set(heartbeat_key(room_id), "alive", ex=60)
        async with resources.session_factory() as db:
            long_ago = datetime.now(UTC) - timedelta(minutes=5)
            await db.execute(update(Round).where(Round.id == room_id).values(started_at=long_ago))
            await db.commit()
        assert await sweep_rooms(resources) == 0
        await resources.redis.delete(heartbeat_key(room_id))
        assert await sweep_rooms(resources) == 1
        await assert_interrupted(resources, room_id)


async def test_only_one_runner_can_own_a_game(resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    await fill_with_bots(resources, room_id)
    outcomes = await asyncio.gather(*(GameRunner(resources).run_round(room_id) for _ in range(4)))
    assert sorted(outcomes) == [False, False, False, True]
    assert await count_rows(resources, Result, Result.round_id == room_id) == 5


async def test_runner_loop_picks_up_full_rooms(resources: Resources, bank: None) -> None:
    room_id = await open_room(resources, 5)
    await fill_with_bots(resources, room_id)
    stop = asyncio.Event()
    loop = asyncio.create_task(GameRunner(resources).run_forever(stop))

    async def finished() -> bool:
        return (await load_room(resources, room_id)).status == RoundStatus.FINISHED

    try:
        await wait_until(finished)
    finally:
        stop.set()
        await loop


async def test_server_clock_comes_from_redis(resources: Resources) -> None:
    first = await now_ms(resources.redis)
    await asyncio.sleep(0.05)
    assert 40 <= await now_ms(resources.redis) - first < 2000
