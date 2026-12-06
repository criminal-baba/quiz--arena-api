import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.access import not_allowed
from app.admin.audit import record_event
from app.core.config import Settings
from app.core.errors import AppError
from app.models import Question, QuestionKind, QuestionStatus, User, UserRole
from app.questions import categories, duplicates, eligibility, game_settings
from app.questions.text import content_hash, normalize
from app.schemas.questions import QuestionIn, QuestionUpdate

EDITABLE_FIELDS = (
    "subcategory_id",
    "difficulty",
    "kind",
    "expires_on",
    "admin_pick",
    "text_en",
    "text_bn",
    "options_en",
    "options_bn",
    "correct_index",
)
UNPUBLISHED = (QuestionStatus.PENDING, QuestionStatus.REJECTED)


def duplicate_question() -> AppError:
    return AppError("duplicate_question", "A question with this English text exists.", 409)


async def hash_exists(db: AsyncSession, digest: str, ignore: uuid.UUID | None = None) -> bool:
    query = select(Question.id).where(Question.content_hash == digest)
    if ignore is not None:
        query = query.where(Question.id != ignore)
    return (await db.execute(query)).first() is not None


def check_expiry(data: QuestionIn, settings: Settings) -> None:
    if data.expires_on is None:
        return
    first = eligibility.today()
    last = first + timedelta(days=settings.current_news_max_days)
    if not first <= data.expires_on <= last:
        raise AppError(
            "invalid_expiry",
            f"Pick a date from today to {settings.current_news_max_days} days ahead.",
            422,
        )


def derived_fields(data: QuestionIn) -> dict[str, str]:
    return {
        "content_hash": content_hash(data.text_en),
        "search_text": normalize(data.text_en)[:500],
        "answer_key": normalize(data.options_en[data.correct_index])[:200],
    }


def build_question(
    data: QuestionIn,
    *,
    is_sample: bool = False,
    status: QuestionStatus = QuestionStatus.ACTIVE,
    created_by: uuid.UUID | None = None,
) -> Question:
    return Question(
        id=uuid.uuid4(),
        **data.model_dump(include=set(EDITABLE_FIELDS)),
        **derived_fields(data),
        status=status,
        is_sample=is_sample,
        created_by=created_by,
    )


def is_moderator(actor: User | None) -> bool:
    return actor is not None and actor.role == UserRole.MODERATOR


async def add_question(
    db: AsyncSession,
    settings: Settings,
    data: QuestionIn,
    actor: User | None,
    *,
    is_sample: bool = False,
) -> tuple[Question, int]:
    if is_moderator(actor) and data.admin_pick:
        raise not_allowed()
    await categories.require_usable_subcategory(db, data.subcategory_id)
    check_expiry(data, settings)
    if await hash_exists(db, content_hash(data.text_en)):
        raise duplicate_question()
    question = build_question(
        data,
        is_sample=is_sample,
        status=QuestionStatus.PENDING if is_moderator(actor) else QuestionStatus.ACTIVE,
        created_by=actor.id if actor else None,
    )
    db.add(question)
    await db.flush()
    matches = 0 if is_sample else await duplicates.flag_similar(db, question)
    await db.refresh(question)
    return question, matches


async def create_question(
    db: AsyncSession, settings: Settings, data: QuestionIn, actor: User
) -> Question:
    question, _ = await add_question(db, settings, data, actor)
    record_event(
        db,
        "question.created",
        actor_user_id=actor.id,
        target_type="question",
        target_id=str(question.id),
    )
    return question


async def get_question(db: AsyncSession, question_id: uuid.UUID, lock: bool = False) -> Question:
    question = await db.get(
        Question, question_id, with_for_update={"key_share": True} if lock else None
    )
    if question is None:
        raise AppError("not_found", "That question does not exist.", 404)
    return question


async def merged_question(
    db: AsyncSession, settings: Settings, question: Question, changes: dict[str, Any]
) -> QuestionIn:
    merged: dict[str, Any] = {name: getattr(question, name) for name in EDITABLE_FIELDS}
    merged.update(changes)
    if merged["kind"] != QuestionKind.CURRENT and "expires_on" not in changes:
        merged["expires_on"] = None
    try:
        checked = QuestionIn.model_validate(merged)
    except ValueError as error:
        raise AppError(
            "invalid_question",
            "Four different options are needed, and only current news has an expiry date.",
            422,
        ) from error
    if "subcategory_id" in changes:
        await categories.require_usable_subcategory(db, checked.subcategory_id)
    if "expires_on" in changes:
        check_expiry(checked, settings)
    if await hash_exists(db, content_hash(checked.text_en), ignore=question.id):
        raise duplicate_question()
    return checked


async def apply_changes(db: AsyncSession, question: Question, checked: QuestionIn) -> None:
    derived = derived_fields(checked)
    reworded = (
        derived["search_text"] != question.search_text
        or derived["answer_key"] != question.answer_key
    )
    for name in EDITABLE_FIELDS:
        setattr(question, name, getattr(checked, name))
    for name, value in derived.items():
        setattr(question, name, value)
    await db.flush()
    if reworded and not question.is_sample:
        await duplicates.flag_similar(db, question)


async def update_question(
    db: AsyncSession,
    settings: Settings,
    question_id: uuid.UUID,
    data: QuestionUpdate,
    actor: User,
) -> Question:
    question = await get_question(db, question_id, lock=True)
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    status = changes.pop("status", None)
    own_draft = question.created_by == actor.id and question.status in UNPUBLISHED
    action = "question.updated"
    if is_moderator(actor):
        if status is not None or "admin_pick" in changes:
            raise not_allowed()
        if question.proposed_by not in (None, actor.id):
            raise AppError("change_waiting", "Another change is waiting for approval.", 409)
        if own_draft:
            checked = await merged_question(db, settings, question, changes)
            await apply_changes(db, question, checked)
            question.status = QuestionStatus.PENDING
        else:
            waiting = {**(question.proposed_changes or {}), **changes}
            checked = await merged_question(db, settings, question, waiting)
            question.proposed_changes = data.model_validate(waiting).model_dump(
                mode="json", exclude_unset=True
            )
            question.proposed_by = actor.id
            action = "question.change_proposed"
    else:
        checked = await merged_question(db, settings, question, changes)
        await apply_changes(db, question, checked)
        if status is not None:
            question.status = status
    record_event(
        db,
        action,
        actor_user_id=actor.id,
        target_type="question",
        target_id=str(question.id),
        details={"fields": sorted(changes) + (["status"] if status else [])},
    )
    await db.flush()
    await db.refresh(question)
    return question


async def review(
    db: AsyncSession,
    settings: Settings,
    question_id: uuid.UUID,
    approve: bool,
    admin_id: uuid.UUID,
) -> Question:
    question = await get_question(db, question_id, lock=True)
    if question.proposed_changes is not None:
        if approve:
            proposed = QuestionUpdate.model_validate(question.proposed_changes)
            changes = proposed.model_dump(exclude_unset=True, exclude_none=True)
            checked = await merged_question(db, settings, question, changes)
            await apply_changes(db, question, checked)
        question.proposed_changes = None
        question.proposed_by = None
        action = "question.change_approved" if approve else "question.change_rejected"
    elif question.status == QuestionStatus.PENDING:
        if approve:
            await categories.require_usable_subcategory(db, question.subcategory_id)
            if question.expires_on is not None and question.expires_on < eligibility.today():
                raise AppError("invalid_expiry", "This news question has expired.", 409)
        question.status = QuestionStatus.ACTIVE if approve else QuestionStatus.REJECTED
        action = "question.approved" if approve else "question.rejected"
    else:
        raise AppError("nothing_to_review", "Nothing is waiting for approval.", 409)
    record_event(
        db, action, actor_user_id=admin_id, target_type="question", target_id=str(question.id)
    )
    await db.flush()
    await db.refresh(question)
    return question


def waiting_for_review() -> Any:
    return or_(Question.status == QuestionStatus.PENDING, Question.proposed_changes.is_not(None))


async def count_selectable(db: AsyncSession, allow_samples: bool, limit: int | None = None) -> int:
    mode = (await game_settings.load(db)).repeat_mode
    query = select(Question.id).where(
        *eligibility.usable(allow_samples),
        eligibility.in_active_category(),
        eligibility.free_for(None),
        or_(eligibility.fresh(), eligibility.reusable(mode, [])),
    )
    if limit is not None:
        query = query.limit(limit)
    counted = select(func.count()).select_from(query.subquery())
    return int((await db.execute(counted)).scalar_one())
