import asyncio
import json
import time
import uuid
from collections import deque
from typing import Annotated, Literal

import sentry_sdk
import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from redis.asyncio.client import PubSub
from sqlalchemy import select

from app.auth.sessions import AuthContext, resolve_session
from app.core.cookies import SESSION_COOKIES
from app.core.errors import AppError
from app.core.resources import Resources
from app.game import messages
from app.game.answers import AnswerOutcome, record_answer
from app.game.events import Message, channel
from app.game.state import COUNTDOWN, QUESTION, load_phase, now_ms
from app.models import (
    Answer,
    Registration,
    RegistrationStatus,
    Round,
    RoundQuestion,
    RoundStatus,
    SessionKind,
)
from app.rooms import service as rooms
from app.rooms.rules import QUESTIONS_PER_GAME

CLOSE_NORMAL = 1000
CLOSE_POLICY = 1008
CLOSE_TOO_BIG = 1009
CLOSE_INTERNAL = 1011
CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_RATE_LIMITED = 4429

MAX_MESSAGE_CHARS = 256
MESSAGE_WINDOW_SECONDS = 10
MAX_MESSAGES_PER_WINDOW = 60
CONNECTS_PER_MINUTE = 30
GAME_MESSAGE_TYPES = frozenset({"countdown", "question"})

router = APIRouter()
log = structlog.get_logger()


class AnswerMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["answer"]
    position: Annotated[int, Field(ge=1, le=QUESTIONS_PER_GAME)]
    choice: Annotated[int, Field(ge=0, le=3)]


class PingMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["ping"]


CLIENT_MESSAGE: TypeAdapter[AnswerMessage | PingMessage] = TypeAdapter(
    Annotated[AnswerMessage | PingMessage, Field(discriminator="type")]
)


class GameConnection:
    def __init__(
        self,
        websocket: WebSocket,
        resources: Resources,
        room_id: uuid.UUID,
        context: AuthContext,
    ) -> None:
        self.websocket = websocket
        self.resources = resources
        self.room_id = room_id
        self.user_id = context.user.id
        self.session_id = context.session.id
        self.membership_final = False
        self.is_private = False
        self._send_lock = asyncio.Lock()

    async def send(self, message: Message) -> None:
        async with self._send_lock:
            await self.websocket.send_json(message)

    async def close(self, code: int) -> None:
        async with self._send_lock:
            await self.websocket.close(code=code)

    async def has_seat(self, *, include_refunded: bool = False) -> bool:
        allowed = [RegistrationStatus.JOINED]
        if include_refunded:
            allowed.append(RegistrationStatus.REFUNDED)
        async with self.resources.session_factory() as db:
            query = select(Registration.id).where(
                Registration.round_id == self.room_id,
                Registration.user_id == self.user_id,
                Registration.status.in_(allowed),
            )
            return (await db.execute(query)).first() is not None

    async def was_removed(self) -> bool:
        async with self.resources.session_factory() as db:
            return await rooms.was_removed(db, self.room_id, self.user_id)

    async def lost_private_seat(self, message: Message) -> bool:
        if not self.is_private or self.membership_final or message["type"] != "seats":
            return False
        if await self.has_seat():
            return False
        if await self.was_removed():
            await self.send(messages.removed())
        await self.close(CLOSE_FORBIDDEN)
        return True

    async def snapshot(self) -> tuple[Message, Round]:
        async with self.resources.session_factory() as db:
            room = await db.get_one(Round, self.room_id)
            answered = await db.execute(
                select(Answer.position)
                .where(Answer.round_id == self.room_id, Answer.user_id == self.user_id)
                .order_by(Answer.position)
            )
            state: Message = {
                "type": "state",
                "room": {
                    "id": str(room.id),
                    "size": room.size,
                    "status": room.status,
                    "seats_taken": room.seats_taken,
                    "winner_places": room.winner_places,
                    "fairness_code": room.draw_commitment,
                },
                "answered_positions": list(answered.scalars()),
                "starts_in_ms": None,
                "question": None,
            }
            if room.status != RoundStatus.RUNNING:
                return state, room
            phase = await load_phase(self.resources.redis, self.room_id)
            if phase is None:
                return state, room
            now = await now_ms(self.resources.redis)
            if phase.phase == COUNTDOWN:
                state["starts_in_ms"] = max(phase.at_ms - now, 0)
            elif phase.phase == QUESTION:
                window_ms = int(self.resources.settings.question_seconds * 1000)
                remaining = phase.at_ms + window_ms - now
                if remaining > 0:
                    item = (
                        await db.execute(
                            select(RoundQuestion).where(
                                RoundQuestion.round_id == self.room_id,
                                RoundQuestion.position == phase.position,
                            )
                        )
                    ).scalar_one()
                    state["question"] = messages.question(item, window_ms, remaining)
            return state, room

    async def forward_events(self, pubsub: PubSub) -> None:
        while True:
            raw = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if raw is None:
                continue
            message: Message = json.loads(raw["data"])
            if await self.lost_private_seat(message):
                return
            if message["type"] in GAME_MESSAGE_TYPES and not self.membership_final:
                if not await self.has_seat():
                    await self.close(CLOSE_FORBIDDEN)
                    return
                self.membership_final = True
            await self.send(message)
            if message["type"] in messages.TERMINAL_TYPES:
                await self.close(CLOSE_NORMAL)
                return

    async def receive_messages(self) -> None:
        recent: deque[float] = deque()
        while True:
            text = await self.websocket.receive_text()
            now = time.monotonic()
            recent.append(now)
            while recent[0] < now - MESSAGE_WINDOW_SECONDS:
                recent.popleft()
            if len(recent) > MAX_MESSAGES_PER_WINDOW:
                await self.close(CLOSE_POLICY)
                return
            if len(text) > MAX_MESSAGE_CHARS:
                await self.close(CLOSE_TOO_BIG)
                return
            try:
                message = CLIENT_MESSAGE.validate_json(text)
            except ValidationError:
                await self.send(messages.problem("invalid_message"))
                continue
            if isinstance(message, PingMessage):
                await self.send({"type": "pong"})
                continue
            received = await now_ms(self.resources.redis)
            outcome = await record_answer(
                self.resources,
                self.room_id,
                self.user_id,
                message.position,
                message.choice,
                received,
                self.session_id,
            )
            if outcome is AnswerOutcome.SIGNED_OUT:
                await self.close(CLOSE_UNAUTHENTICATED)
                return
            await self.send(messages.answer_result(message.position, outcome))

    async def run(self) -> None:
        async with self.resources.redis.pubsub() as pubsub:
            await pubsub.subscribe(channel(self.room_id))
            await pubsub.get_message(timeout=5.0)
            state, room = await self.snapshot()
            await self.send(state)
            if room.status == RoundStatus.FINISHED:
                await self.send(messages.finished())
                await self.close(CLOSE_NORMAL)
                return
            if room.status == RoundStatus.CANCELLED:
                await self.send(messages.cancelled(room.cancel_reason or "cancelled"))
                await self.close(CLOSE_NORMAL)
                return
            self.membership_final = room.status != RoundStatus.OPEN
            self.is_private = room.is_private

            tasks = [
                asyncio.create_task(self.forward_events(pubsub)),
                asyncio.create_task(self.receive_messages()),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            for task in done:
                task.result()


async def _authenticate(websocket: WebSocket, resources: Resources) -> AuthContext | None:
    token = websocket.cookies.get(SESSION_COOKIES[SessionKind.PLAYER])
    if not token:
        return None
    async with resources.session_factory() as db:
        return await resolve_session(db, token, SessionKind.PLAYER, resources.settings)


@router.websocket("/ws/game/{room_id}")
async def game_socket(websocket: WebSocket, room_id: uuid.UUID) -> None:
    resources: Resources = websocket.app.state.resources
    origin = websocket.headers.get("origin")
    if origin is not None and origin not in resources.settings.allowed_origins:
        await websocket.close(code=CLOSE_POLICY)
        return
    await websocket.accept()
    try:
        context = await _authenticate(websocket, resources)
        if context is None:
            await websocket.close(code=CLOSE_UNAUTHENTICATED)
            return
        try:
            await resources.limiter.hit("ws", str(context.user.id), CONNECTS_PER_MINUTE, 60)
        except AppError:
            await websocket.close(code=CLOSE_RATE_LIMITED)
            return
        connection = GameConnection(websocket, resources, room_id, context)
        if not await connection.has_seat(include_refunded=True):
            await websocket.close(code=CLOSE_FORBIDDEN)
            return
        await connection.run()
    except WebSocketDisconnect:
        return
    except Exception as error:
        sentry_sdk.capture_exception(error)
        log.error("game_socket_failed", error=type(error).__name__)
        try:
            await websocket.close(code=CLOSE_INTERNAL)
        except RuntimeError, WebSocketDisconnect:
            return
