import uuid
from datetime import UTC, datetime

from sqlalchemy import literal, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Question,
    QuestionExposure,
    Registration,
    RegistrationStatus,
    User,
)


async def reserve(db: AsyncSession, round_id: uuid.UUID, question_ids: list[uuid.UUID]) -> None:
    await release(db, round_id)
    await db.execute(
        update(Question)
        .where(Question.id.in_(question_ids), Question.is_sample.is_(False))
        .values(reserved_round_id=round_id, updated_at=Question.updated_at)
    )


async def release(db: AsyncSession, round_id: uuid.UUID) -> None:
    await db.execute(
        update(Question)
        .where(Question.reserved_round_id == round_id)
        .values(reserved_round_id=None, updated_at=Question.updated_at)
    )


async def mark_shown(db: AsyncSession, round_id: uuid.UUID, question_id: uuid.UUID) -> None:
    real = await db.execute(
        update(Question)
        .where(Question.id == question_id, Question.is_sample.is_(False))
        .values(
            used_at=datetime.now(UTC),
            updated_at=Question.updated_at,
        )
        .returning(Question.id)
    )
    if real.first() is None:
        return
    seen_by = (
        select(Registration.user_id, literal(question_id), literal(round_id))
        .join(User, User.id == Registration.user_id)
        .where(
            Registration.round_id == round_id,
            Registration.status == RegistrationStatus.JOINED,
            User.is_bot.is_(False),
        )
    )
    await db.execute(
        insert(QuestionExposure)
        .from_select(["user_id", "question_id", "round_id"], seen_by)
        .on_conflict_do_nothing()
    )
