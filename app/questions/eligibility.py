import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime

from sqlalchemy import ColumnElement, and_, exists, or_, select
from sqlalchemy.orm import aliased

from app.models import (
    Category,
    DuplicateStatus,
    Question,
    QuestionDuplicate,
    QuestionExposure,
    QuestionKind,
    QuestionStatus,
    RepeatMode,
)


def today() -> date:
    return datetime.now(UTC).date()


def in_active_category() -> ColumnElement[bool]:
    child, parent = aliased(Category), aliased(Category)
    return exists(
        select(child.id)
        .join(parent, parent.id == child.parent_id)
        .where(child.id == Question.subcategory_id, child.is_active, parent.is_active)
    )


def usable(allow_samples: bool) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [
        Question.status == QuestionStatus.ACTIVE,
        or_(Question.expires_on.is_(None), Question.expires_on >= today()),
        ~exists().where(
            QuestionDuplicate.question_id == Question.id,
            QuestionDuplicate.status == DuplicateStatus.OPEN,
        ),
    ]
    if not allow_samples:
        conditions.append(Question.is_sample.is_(False))
    return conditions


def free_for(round_id: uuid.UUID | None) -> ColumnElement[bool]:
    unreserved = Question.reserved_round_id.is_(None)
    if round_id is None:
        return unreserved
    return or_(unreserved, Question.reserved_round_id == round_id)


def fresh() -> ColumnElement[bool]:
    return Question.used_at.is_(None)


def reusable(mode: str, player_ids: Sequence[uuid.UUID]) -> ColumnElement[bool]:
    conditions: list[ColumnElement[bool]] = [Question.used_at.is_not(None)]
    if mode != RepeatMode.ONCE_PER_PLAYER:
        conditions.append(Question.kind == QuestionKind.IMPORTANT)
    if player_ids:
        conditions.append(
            ~exists().where(
                QuestionExposure.question_id == Question.id,
                QuestionExposure.user_id.in_(player_ids),
            )
        )
    return and_(*conditions)
