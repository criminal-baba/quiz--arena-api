import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from app.core.resources import Resources
from app.models import Category, Question, RoundQuestion
from app.questions.service import build_question
from app.schemas.questions import QuestionIn

LEVELS = ("easy", "medium", "hard")


async def add_category(
    resources: Resources, name: str, parent_id: uuid.UUID | None = None
) -> uuid.UUID:
    async with resources.session_factory() as db:
        category = Category(
            id=uuid.uuid4(), parent_id=parent_id, name_en=name, name_bn=name, is_active=True
        )
        db.add(category)
        await db.commit()
        return category.id


def body(subcategory_id: uuid.UUID, text: str, **changes: Any) -> dict[str, Any]:
    return {
        "subcategory_id": str(subcategory_id),
        "difficulty": "easy",
        "text_en": text,
        "text_bn": text,
        "options_en": ["alpha", "beta", "gamma", "delta"],
        "options_bn": ["ক", "খ", "গ", "ঘ"],
        "correct_index": 0,
        **changes,
    }


async def build_bank(
    resources: Resources,
    categories: int = 6,
    subcategories: int = 2,
    per_level: int = 4,
    **changes: Any,
) -> list[uuid.UUID]:
    made: list[uuid.UUID] = []
    tag = uuid.uuid4().hex[:6]
    for number in range(categories):
        top = await add_category(resources, f"{tag} top {number}")
        for part in range(subcategories):
            child = await add_category(resources, f"{tag} part {part}", top)
            async with resources.session_factory() as db:
                for level in LEVELS:
                    for item in range(per_level):
                        text = f"{tag} {number}-{part}-{level}-{item} {uuid.uuid4().hex}"
                        data = QuestionIn.model_validate(
                            body(child, text, difficulty=level, **changes)
                        )
                        question = build_question(data)
                        db.add(question)
                        made.append(question.id)
                await db.commit()
    return made


async def questions_of(resources: Resources, round_id: uuid.UUID) -> list[Question]:
    async with resources.session_factory() as db:
        query = (
            select(Question)
            .join(RoundQuestion, RoundQuestion.question_id == Question.id)
            .where(RoundQuestion.round_id == round_id)
            .order_by(RoundQuestion.position)
        )
        return list((await db.execute(query)).scalars())


async def parents(resources: Resources) -> dict[uuid.UUID, uuid.UUID]:
    async with resources.session_factory() as db:
        rows = await db.execute(select(Category.id, Category.parent_id))
        return {child: parent for child, parent in rows if parent is not None}


async def change_questions(resources: Resources, ids: list[uuid.UUID], **values: Any) -> None:
    async with resources.session_factory() as db:
        await db.execute(update(Question).where(Question.id.in_(ids)).values(**values))
        await db.commit()


async def mark_used(resources: Resources, ids: list[uuid.UUID]) -> None:
    await change_questions(resources, ids, used_at=datetime.now(UTC))
