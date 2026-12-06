import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.access import only_admins
from app.core.deps import AdminDep, DbDep, ResourcesDep
from app.core.errors import AppError
from app.models import (
    Category,
    Difficulty,
    DuplicateStatus,
    Question,
    QuestionDuplicate,
    QuestionKind,
    QuestionStatus,
)
from app.questions import categories, duplicates, service
from app.questions.importer import MAX_BYTES, import_questions
from app.schemas.questions import (
    CategoryIn,
    CategoryOut,
    CategoryUpdate,
    DuplicateOut,
    DuplicatePage,
    ImportReport,
    QuestionIn,
    QuestionOut,
    QuestionPage,
    QuestionUpdate,
)

admin_router = APIRouter()
ADMINS = [Depends(only_admins)]


@admin_router.get("/categories", response_model=list[CategoryOut])
async def list_categories(db: DbDep) -> list[CategoryOut]:
    rows = await db.execute(select(Category).order_by(Category.name_en, Category.id))
    return [CategoryOut.model_validate(row) for row in rows.scalars()]


@admin_router.post(
    "/categories",
    response_model=CategoryOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=ADMINS,
)
async def add_category(data: CategoryIn, context: AdminDep, db: DbDep) -> CategoryOut:
    category = await categories.create(db, data, context.user.id)
    await db.commit()
    return CategoryOut.model_validate(category)


@admin_router.patch("/categories/{category_id}", response_model=CategoryOut, dependencies=ADMINS)
async def edit_category(
    category_id: uuid.UUID, data: CategoryUpdate, context: AdminDep, db: DbDep
) -> CategoryOut:
    category = await categories.update(db, category_id, data, context.user.id)
    await db.commit()
    return CategoryOut.model_validate(category)


@admin_router.get("/questions", response_model=QuestionPage)
async def list_questions(
    db: DbDep,
    category_id: uuid.UUID | None = None,
    state: Annotated[QuestionStatus | None, Query(alias="status")] = None,
    difficulty: Difficulty | None = None,
    kind: QuestionKind | None = None,
    admin_pick: bool | None = None,
    used: bool | None = None,
    needs_review: bool | None = None,
    search: Annotated[str | None, Query(min_length=3, max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> QuestionPage:
    conditions: list[ColumnElement[bool]] = []
    if category_id is not None:
        children = select(Category.id).where(
            or_(Category.id == category_id, Category.parent_id == category_id)
        )
        conditions.append(Question.subcategory_id.in_(children))
    if state is not None:
        conditions.append(Question.status == state)
    if difficulty is not None:
        conditions.append(Question.difficulty == difficulty)
    if kind is not None:
        conditions.append(Question.kind == kind)
    if admin_pick is not None:
        conditions.append(Question.admin_pick.is_(admin_pick))
    if used is not None:
        conditions.append(Question.used_at.is_not(None) if used else Question.used_at.is_(None))
    if needs_review:
        conditions.append(service.waiting_for_review())
    if search is not None:
        conditions.append(Question.search_text.contains(search.casefold(), autoescape=True))
    total = (
        await db.execute(select(func.count()).select_from(Question).where(*conditions))
    ).scalar_one()
    rows = await db.execute(
        select(Question)
        .where(*conditions)
        .order_by(Question.created_at.desc(), Question.id)
        .limit(limit)
        .offset(offset)
    )
    return QuestionPage(
        items=[QuestionOut.model_validate(row) for row in rows.scalars()], total=total
    )


@admin_router.post("/questions", response_model=QuestionOut, status_code=status.HTTP_201_CREATED)
async def add_question(
    data: QuestionIn, context: AdminDep, db: DbDep, resources: ResourcesDep
) -> QuestionOut:
    question = await service.create_question(db, resources.settings, data, context.user)
    await db.commit()
    return QuestionOut.model_validate(question)


@admin_router.post("/questions/import", response_model=ImportReport)
async def import_csv(
    request: Request,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    dry_run: bool = False,
) -> ImportReport:
    if not request.headers.get("content-type", "").startswith("text/csv"):
        raise AppError("invalid_csv", "Send the file as text/csv.", 415)
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > MAX_BYTES:
            raise AppError("file_too_large", "The CSV file is larger than 1 MB.", 413)
    report = await import_questions(
        db, resources.settings, bytes(content), actor=context.user, dry_run=dry_run
    )
    await db.commit()
    return report


@admin_router.get("/questions/duplicates", response_model=DuplicatePage, dependencies=ADMINS)
async def list_duplicates(
    db: DbDep,
    state: Annotated[DuplicateStatus, Query(alias="status")] = DuplicateStatus.OPEN,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DuplicatePage:
    pairs, total = await duplicates.list_pairs(db, state, limit, offset)
    return DuplicatePage(
        items=[duplicate_out(pair, question, other) for pair, question, other in pairs],
        total=total,
    )


def duplicate_out(pair: QuestionDuplicate, question: Question, other: Question) -> DuplicateOut:
    return DuplicateOut(
        id=pair.id,
        similarity=pair.similarity,
        same_answer=pair.same_answer,
        status=pair.status,
        question=QuestionOut.model_validate(question),
        other=QuestionOut.model_validate(other),
    )


async def decide_duplicate(
    db: AsyncSession, pair_id: uuid.UUID, outcome: DuplicateStatus, admin_id: uuid.UUID
) -> DuplicateOut:
    pair = await duplicates.resolve(db, pair_id, outcome, admin_id)
    await db.commit()
    question = await db.get_one(Question, pair.question_id, populate_existing=True)
    other = await db.get_one(Question, pair.other_id, populate_existing=True)
    return duplicate_out(pair, question, other)


@admin_router.post(
    "/questions/duplicates/{pair_id}/dismiss", response_model=DuplicateOut, dependencies=ADMINS
)
async def keep_both(pair_id: uuid.UUID, context: AdminDep, db: DbDep) -> DuplicateOut:
    return await decide_duplicate(db, pair_id, DuplicateStatus.DISMISSED, context.user.id)


@admin_router.post(
    "/questions/duplicates/{pair_id}/confirm", response_model=DuplicateOut, dependencies=ADMINS
)
async def retire_newer(pair_id: uuid.UUID, context: AdminDep, db: DbDep) -> DuplicateOut:
    return await decide_duplicate(db, pair_id, DuplicateStatus.CONFIRMED, context.user.id)


@admin_router.get("/questions/{question_id}", response_model=QuestionOut)
async def read_question(question_id: uuid.UUID, db: DbDep) -> QuestionOut:
    return QuestionOut.model_validate(await service.get_question(db, question_id))


@admin_router.patch("/questions/{question_id}", response_model=QuestionOut)
async def edit_question(
    question_id: uuid.UUID,
    data: QuestionUpdate,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
) -> QuestionOut:
    question = await service.update_question(
        db, resources.settings, question_id, data, context.user
    )
    await db.commit()
    return QuestionOut.model_validate(question)


async def decide_review(
    db: AsyncSession,
    resources: ResourcesDep,
    question_id: uuid.UUID,
    approve: bool,
    admin_id: uuid.UUID,
) -> QuestionOut:
    question = await service.review(db, resources.settings, question_id, approve, admin_id)
    await db.commit()
    return QuestionOut.model_validate(question)


@admin_router.post(
    "/questions/{question_id}/approve", response_model=QuestionOut, dependencies=ADMINS
)
async def approve_question(
    question_id: uuid.UUID, context: AdminDep, db: DbDep, resources: ResourcesDep
) -> QuestionOut:
    return await decide_review(db, resources, question_id, True, context.user.id)


@admin_router.post(
    "/questions/{question_id}/reject", response_model=QuestionOut, dependencies=ADMINS
)
async def reject_question(
    question_id: uuid.UUID, context: AdminDep, db: DbDep, resources: ResourcesDep
) -> QuestionOut:
    return await decide_review(db, resources, question_id, False, context.user.id)
