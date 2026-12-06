import uuid

from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.admin.audit import record_event
from app.core.errors import AppError
from app.models import DuplicateStatus, Question, QuestionDuplicate, QuestionStatus

SAME_ANSWER_SIMILARITY = 0.4
ANY_ANSWER_SIMILARITY = 0.85
MOST_MATCHES = 5


async def flag_similar(db: AsyncSession, question: Question) -> int:
    await db.execute(
        delete(QuestionDuplicate).where(
            QuestionDuplicate.question_id == question.id,
            QuestionDuplicate.status == DuplicateStatus.OPEN,
        )
    )
    await db.execute(
        text(f"SET LOCAL pg_trgm.similarity_threshold = {float(SAME_ANSWER_SIMILARITY)}")
    )
    judged = await db.execute(
        select(QuestionDuplicate.question_id, QuestionDuplicate.other_id).where(
            or_(
                QuestionDuplicate.question_id == question.id,
                QuestionDuplicate.other_id == question.id,
            )
        )
    )
    known = {item for pair in judged for item in pair} | {question.id}
    similarity = func.similarity(Question.search_text, question.search_text)
    same_answer = Question.answer_key == question.answer_key
    matches = await db.execute(
        select(Question.id, similarity, same_answer)
        .where(
            Question.search_text.op("%")(question.search_text),
            Question.id.not_in(known),
            Question.status != QuestionStatus.REJECTED,
            or_(
                similarity >= ANY_ANSWER_SIMILARITY,
                and_(same_answer, similarity >= SAME_ANSWER_SIMILARITY),
            ),
        )
        .order_by(similarity.desc(), Question.id)
        .limit(MOST_MATCHES)
    )
    found = 0
    for other_id, score, answers_match in matches:
        db.add(
            QuestionDuplicate(
                question_id=question.id,
                other_id=other_id,
                similarity=round(float(score), 3),
                same_answer=bool(answers_match),
                status=DuplicateStatus.OPEN,
            )
        )
        found += 1
    await db.flush()
    return found


async def list_pairs(
    db: AsyncSession, status: DuplicateStatus, limit: int, offset: int
) -> tuple[list[tuple[QuestionDuplicate, Question, Question]], int]:
    newer, older = aliased(Question), aliased(Question)
    total = await db.execute(
        select(func.count())
        .select_from(QuestionDuplicate)
        .where(QuestionDuplicate.status == status)
    )
    rows = await db.execute(
        select(QuestionDuplicate, newer, older)
        .join(newer, newer.id == QuestionDuplicate.question_id)
        .join(older, older.id == QuestionDuplicate.other_id)
        .where(QuestionDuplicate.status == status)
        .order_by(QuestionDuplicate.similarity.desc(), QuestionDuplicate.id)
        .limit(limit)
        .offset(offset)
    )
    return [(pair, first, second) for pair, first, second in rows], total.scalar_one()


async def resolve(
    db: AsyncSession, pair_id: uuid.UUID, outcome: DuplicateStatus, admin_id: uuid.UUID
) -> QuestionDuplicate:
    pair = await db.get(QuestionDuplicate, pair_id, with_for_update=True)
    if pair is None:
        raise AppError("not_found", "That duplicate entry does not exist.", 404)
    if pair.status != DuplicateStatus.OPEN:
        raise AppError("already_decided", "This pair was already decided.", 409)
    pair.status = outcome
    pair.resolved_by = admin_id
    if outcome is DuplicateStatus.CONFIRMED:
        question = await db.get_one(Question, pair.question_id)
        question.status = QuestionStatus.RETIRED
        question.proposed_changes = None
        question.proposed_by = None
    record_event(
        db,
        f"duplicate.{outcome.value}",
        actor_user_id=admin_id,
        target_type="question",
        target_id=str(pair.question_id),
        details={"other_id": str(pair.other_id)},
    )
    await db.flush()
    return pair
