import asyncio
import contextlib
import functools
import signal
import uuid
from datetime import UTC, datetime

import sentry_sdk
import structlog
from redis.exceptions import RedisError
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.monitoring import configure_monitoring
from app.core.resources import Resources, build_resources
from app.core.security import new_token
from app.game import bots, messages
from app.game.events import publish
from app.game.finalise import finalise_round
from app.game.state import (
    COUNTDOWN,
    QUESTION,
    LivePhase,
    heartbeat_key,
    mark_opened,
    now_ms,
    phase_key,
    save_phase,
)
from app.models import Registration, RegistrationStatus, Round, RoundQuestion, RoundStatus, User
from app.questions import usage
from app.rooms.rules import QUESTIONS_PER_GAME
from app.rooms.sweeper import cancel_round, sweep_rooms

log = structlog.get_logger()


class RoundStopped(Exception):
    pass


class HeartbeatLost(Exception):
    pass


class GameRunner:
    def __init__(self, resources: Resources) -> None:
        self.resources = resources
        self.settings = resources.settings
        self.redis = resources.redis
        self.tasks: dict[uuid.UUID, asyncio.Task[bool]] = {}

    @property
    def _heartbeat_ms(self) -> int:
        return int(self.settings.runner_heartbeat_ttl_seconds * 1000)

    async def claim(self, round_id: uuid.UUID) -> str | None:
        token = new_token()
        key = heartbeat_key(round_id)
        if not await self.redis.set(key, token, nx=True, px=self._heartbeat_ms):
            return None
        async with self.resources.session_factory() as db:
            claimed = await db.execute(
                update(Round)
                .where(Round.id == round_id, Round.status == RoundStatus.READY)
                .values(status=RoundStatus.RUNNING, started_at=datetime.now(UTC))
                .returning(Round.id)
            )
            started = claimed.first() is not None
            await db.commit()
        if not started:
            await self.redis.delete(key)
            return None
        return token

    async def run_round(self, round_id: uuid.UUID) -> bool:
        token = await self.claim(round_id)
        if token is None:
            return False
        log.info("round_started", round_id=str(round_id))
        heartbeat = asyncio.create_task(self._keep_alive(round_id, token))
        try:
            await self._play(round_id, heartbeat)
        except RoundStopped:
            log.info("round_stopped", round_id=str(round_id))
            return False
        except asyncio.CancelledError:
            await self._abort(round_id)
            raise
        except Exception as error:
            sentry_sdk.capture_exception(error)
            log.exception("round_failed", round_id=str(round_id))
            await self._abort(round_id)
            return False
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, HeartbeatLost, RedisError):
                await heartbeat
            await self._release(round_id, token)
        log.info("round_finished", round_id=str(round_id))
        return True

    async def _keep_alive(self, round_id: uuid.UUID, token: str) -> None:
        key = heartbeat_key(round_id)
        while True:
            await asyncio.sleep(self.settings.runner_heartbeat_ttl_seconds / 4)
            if await self.redis.get(key) != token:
                raise HeartbeatLost
            await self.redis.pexpire(key, self._heartbeat_ms)

    async def _ensure_alive(self, round_id: uuid.UUID, heartbeat: asyncio.Task[None]) -> None:
        if heartbeat.done():
            raise HeartbeatLost
        async with self.resources.session_factory() as db:
            status = (
                await db.execute(select(Round.status).where(Round.id == round_id))
            ).scalar_one()
        if status != RoundStatus.RUNNING:
            raise RoundStopped

    async def _load(self, round_id: uuid.UUID) -> tuple[list[RoundQuestion], list[uuid.UUID]]:
        async with self.resources.session_factory() as db:
            questions = await db.execute(
                select(RoundQuestion)
                .where(RoundQuestion.round_id == round_id)
                .order_by(RoundQuestion.position)
            )
            bot_ids = await db.execute(
                select(User.id)
                .join(Registration, Registration.user_id == User.id)
                .where(
                    Registration.round_id == round_id,
                    Registration.status == RegistrationStatus.JOINED,
                    User.is_bot,
                )
            )
            return list(questions.scalars()), list(bot_ids.scalars())

    async def _play(self, round_id: uuid.UUID, heartbeat: asyncio.Task[None]) -> None:
        questions, bot_ids = await self._load(round_id)
        if len(questions) != QUESTIONS_PER_GAME:
            raise RuntimeError("the round does not have a full question set")
        window_ms = int(self.settings.question_seconds * 1000)
        countdown_ms = int(self.settings.countdown_seconds * 1000)
        starts_at = await now_ms(self.redis) + countdown_ms
        await save_phase(self.redis, round_id, LivePhase(COUNTDOWN, 0, starts_at))
        await publish(self.redis, round_id, messages.countdown(countdown_ms))
        await asyncio.sleep(self.settings.countdown_seconds)

        for item in questions:
            await self._ensure_alive(round_id, heartbeat)
            await self._mark_shown(round_id, item.question_id)
            opened = await now_ms(self.redis)
            await mark_opened(self.redis, round_id, item.position, opened)
            await save_phase(self.redis, round_id, LivePhase(QUESTION, item.position, opened))
            await publish(self.redis, round_id, messages.question(item, window_ms, window_ms))
            await self._wait_window(round_id, bot_ids, item)
            await asyncio.sleep(self.settings.question_gap_seconds)

        await self._ensure_alive(round_id, heartbeat)
        async with self.resources.session_factory() as db:
            if not await finalise_round(db, self.settings, round_id):
                raise RoundStopped
        await publish(self.redis, round_id, messages.finished())

    async def _mark_shown(self, round_id: uuid.UUID, question_id: uuid.UUID) -> None:
        async with self.resources.session_factory() as db:
            await usage.mark_shown(db, round_id, question_id)
            await db.commit()

    async def _wait_window(
        self, round_id: uuid.UUID, bot_ids: list[uuid.UUID], item: RoundQuestion
    ) -> None:
        closes_in = self.settings.question_seconds + self.settings.answer_grace_ms / 1000
        async with asyncio.TaskGroup() as group:
            group.create_task(asyncio.sleep(closes_in))
            if bot_ids:
                group.create_task(
                    bots.play_question(
                        self.resources, round_id, bot_ids, item.position, item.correct_index
                    )
                )

    async def _abort(self, round_id: uuid.UUID) -> None:
        try:
            await cancel_round(self.resources, round_id, "game_interrupted")
        except Exception as error:
            sentry_sdk.capture_exception(error)
            log.error("round_cancel_failed", round_id=str(round_id), error=type(error).__name__)

    async def _release(self, round_id: uuid.UUID, token: str) -> None:
        with contextlib.suppress(RedisError):
            if await self.redis.get(heartbeat_key(round_id)) == token:
                await self.redis.delete(heartbeat_key(round_id), phase_key(round_id))

    async def start_ready_rounds(self) -> None:
        async with self.resources.session_factory() as db:
            ready = list(
                (
                    await db.execute(select(Round.id).where(Round.status == RoundStatus.READY))
                ).scalars()
            )
        for round_id in ready:
            if round_id not in self.tasks:
                task = asyncio.create_task(self.run_round(round_id))
                self.tasks[round_id] = task
                task.add_done_callback(functools.partial(self._forget, round_id))

    def _forget(self, round_id: uuid.UUID, task: asyncio.Task[bool]) -> None:
        self.tasks.pop(round_id, None)
        if not task.cancelled() and task.exception() is not None:
            log.error("round_task_failed", round_id=str(round_id))

    async def run_forever(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                try:
                    await self.start_ready_rounds()
                except Exception as error:
                    sentry_sdk.capture_exception(error)
                    log.error("runner_poll_failed", error=type(error).__name__)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.settings.runner_poll_seconds)
        finally:
            running = list(self.tasks.values())
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)


async def serve() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    configure_monitoring(settings)
    resources = build_resources(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_number, stop.set)
    try:
        try:
            await sweep_rooms(resources)
        except Exception as error:
            log.error("startup_sweep_failed", error=type(error).__name__)
        log.info("game_runner_started")
        await GameRunner(resources).run_forever(stop)
    finally:
        await resources.close()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve())
