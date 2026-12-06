import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import uvicorn
from fastapi import FastAPI
from sqlalchemy import func, select
from websockets.asyncio.client import ClientConnection, connect
from websockets.typing import Origin

from app.auth.sessions import create_session
from app.core.resources import Resources
from app.game import bots
from app.ledger import service as ledger
from app.models import CoinEntry, Round, RoundStatus, SessionKind, User, UserRole
from app.questions.samples import seed_sample_questions
from app.rooms import service as rooms
from tests.helpers import ORIGIN, ApiClient


def new_key() -> str:
    return uuid.uuid4().hex


async def seed_questions(resources: Resources) -> None:
    async with resources.session_factory() as db:
        await seed_sample_questions(db, resources.settings)


class Player:
    def __init__(self, user_id: uuid.UUID, client: ApiClient, token: str) -> None:
        self.id = user_id
        self.client = client
        self.token = token

    async def join(self, room_id: uuid.UUID | str, key: str | None = None) -> Any:
        return await self.client.post(f"/rooms/{room_id}/join", key=key or new_key())

    async def leave(self, room_id: uuid.UUID | str, key: str | None = None) -> Any:
        return await self.client.post(f"/rooms/{room_id}/leave", key=key or new_key())

    async def balance(self) -> int:
        value: int = (await self.client.get("/me/coins")).json()["balance"]
        return value


@asynccontextmanager
async def players(app: FastAPI, count: int, coins: int = 100) -> AsyncIterator[list[Player]]:
    resources: Resources = app.state.resources
    created: list[Player] = []
    async with resources.session_factory() as db:
        for number in range(count):
            user = User(
                id=uuid.uuid4(),
                role=UserRole.PLAYER,
                phone=f"+88017{uuid.uuid4().int % 100_000_000:08d}",
                display_name=f"Player {number + 1}",
                password_hash="!",
                phone_verified_at=datetime.now(UTC),
            )
            db.add(user)
            await db.flush()
            ledger.grant_signup_coins(db, user.id, coins)
            token = create_session(db, user, SessionKind.PLAYER, resources.settings, None, None)
            client = ApiClient(app)
            client.http.cookies.set("qa_session", token, domain="api.test")
            created.append(Player(user.id, client, token))
        await db.commit()
    try:
        yield created
    finally:
        for player in created:
            await player.client.http.aclose()


async def open_room(resources: Resources, size: int) -> uuid.UUID:
    async with resources.session_factory() as db:
        await rooms.ensure_open_rooms(db, resources.settings)
        await db.commit()
        query = select(Round.id).where(
            Round.size == size, Round.status == RoundStatus.OPEN, Round.auto_managed
        )
        return (await db.execute(query)).scalar_one()


async def fill_with_bots(resources: Resources, room_id: uuid.UUID, count: int | None = None) -> int:
    async with resources.session_factory() as db:
        _, added, _ = await bots.fill_with_bots(db, resources.settings, room_id, count)
        await db.commit()
        return added


async def load_room(resources: Resources, room_id: uuid.UUID) -> Round:
    async with resources.session_factory() as db:
        return await db.get_one(Round, room_id)


async def ledger_kinds(resources: Resources, user_id: uuid.UUID) -> list[str]:
    async with resources.session_factory() as db:
        query = (
            select(CoinEntry.kind).where(CoinEntry.user_id == user_id).order_by(CoinEntry.sequence)
        )
        return list((await db.execute(query)).scalars())


async def count_rows(resources: Resources, model: type, *conditions: Any) -> int:
    async with resources.session_factory() as db:
        query = select(func.count()).select_from(model).where(*conditions)
        return int((await db.execute(query)).scalar_one())


async def wait_until(check: Any, timeout: float = 15.0) -> None:
    async with asyncio.timeout(timeout):
        while not await check():
            await asyncio.sleep(0.03)


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[str]:
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    async with asyncio.timeout(10):
        while not server.started:
            await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"ws://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def game_socket(
    address: str, room_id: uuid.UUID, token: str | None, origin: str = ORIGIN
) -> connect:
    headers = {"Cookie": f"qa_session={token}"} if token else {}
    return connect(
        f"{address}/ws/game/{room_id}", origin=Origin(origin), additional_headers=headers
    )


async def next_message(socket: ClientConnection, timeout: float = 10.0) -> dict[str, Any]:
    async with asyncio.timeout(timeout):
        message: dict[str, Any] = json.loads(await socket.recv())
        return message


async def read_until(
    socket: ClientConnection, wanted: str, seen: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    while True:
        message = await next_message(socket)
        if seen is not None:
            seen.append(message)
        if message["type"] == wanted:
            return message


async def send_answer(socket: ClientConnection, position: int, choice: int) -> None:
    await socket.send(json.dumps({"type": "answer", "position": position, "choice": choice}))
