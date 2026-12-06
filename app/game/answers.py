import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.resources import Resources
from app.game.state import opened_at
from app.models import (
    Answer,
    Registration,
    RegistrationStatus,
    Round,
    RoundQuestion,
    RoundStatus,
    UserSession,
)


class AnswerOutcome(StrEnum):
    ACCEPTED = "accepted"
    EARLY = "early"
    LATE = "late"
    DUPLICATE = "duplicate"
    CLOSED = "closed"
    SIGNED_OUT = "signed_out"


async def _session_alive(db: AsyncSession, session_id: uuid.UUID) -> bool:
    query = select(UserSession.id).where(
        UserSession.id == session_id,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > datetime.now(UTC),
    )
    return (await db.execute(query)).first() is not None


async def record_answer(
    resources: Resources,
    round_id: uuid.UUID,
    user_id: uuid.UUID,
    position: int,
    choice: int,
    received_ms: int,
    session_id: uuid.UUID | None = None,
) -> AnswerOutcome:
    settings = resources.settings
    window_ms = int(settings.question_seconds * 1000)
    opened = await opened_at(resources.redis, round_id, position)

    async with resources.session_factory() as db:
        if session_id is not None and not await _session_alive(db, session_id):
            return AnswerOutcome.SIGNED_OUT
        status = (
            await db.execute(
                select(Round.status).where(Round.id == round_id).with_for_update(read=True)
            )
        ).scalar_one_or_none()
        if status != RoundStatus.RUNNING:
            return AnswerOutcome.CLOSED
        seated = await db.execute(
            select(Registration.id).where(
                Registration.round_id == round_id,
                Registration.user_id == user_id,
                Registration.status == RegistrationStatus.JOINED,
            )
        )
        if seated.first() is None:
            return AnswerOutcome.CLOSED
        if opened is None or received_ms < opened:
            return AnswerOutcome.EARLY
        elapsed = received_ms - opened
        if elapsed > window_ms + settings.answer_grace_ms:
            return AnswerOutcome.LATE
        correct_index = (
            await db.execute(
                select(RoundQuestion.correct_index).where(
                    RoundQuestion.round_id == round_id, RoundQuestion.position == position
                )
            )
        ).scalar_one()
        stored = await db.execute(
            insert(Answer)
            .values(
                id=uuid.uuid4(),
                round_id=round_id,
                user_id=user_id,
                position=position,
                choice=choice,
                is_correct=choice == correct_index,
                elapsed_ms=min(elapsed, window_ms),
                received_at=datetime.fromtimestamp(received_ms / 1000, UTC),
            )
            .on_conflict_do_nothing()
            .returning(Answer.id)
        )
        if stored.first() is None:
            return AnswerOutcome.DUPLICATE
        await db.commit()
    return AnswerOutcome.ACCEPTED
