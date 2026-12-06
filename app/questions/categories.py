import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.admin.audit import record_event
from app.core.errors import AppError
from app.models import Category
from app.schemas.questions import CategoryIn, CategoryUpdate


def duplicate_category() -> AppError:
    return AppError("duplicate_category", "That category already exists.", 409)


async def find_by_name(
    db: AsyncSession, name_en: str, parent_id: uuid.UUID | None
) -> Category | None:
    parent = Category.parent_id.is_(None) if parent_id is None else Category.parent_id == parent_id
    query = select(Category).where(parent, func.lower(Category.name_en) == name_en.strip().lower())
    return (await db.execute(query)).scalars().first()


async def create(db: AsyncSession, data: CategoryIn, admin_id: uuid.UUID | None) -> Category:
    if data.parent_id is not None:
        parent = await db.get(Category, data.parent_id)
        if parent is None or parent.parent_id is not None:
            raise AppError("invalid_category", "Choose a top-level category as the parent.", 422)
    if await find_by_name(db, data.name_en, data.parent_id):
        raise duplicate_category()
    category = Category(
        id=uuid.uuid4(),
        parent_id=data.parent_id,
        name_en=data.name_en,
        name_bn=data.name_bn,
        is_active=True,
    )
    db.add(category)
    await db.flush()
    record_event(
        db,
        "category.created",
        actor_user_id=admin_id,
        target_type="category",
        target_id=str(category.id),
    )
    return category


async def update(
    db: AsyncSession, category_id: uuid.UUID, data: CategoryUpdate, admin_id: uuid.UUID
) -> Category:
    category = await db.get(Category, category_id)
    if category is None:
        raise AppError("not_found", "That category does not exist.", 404)
    changes = data.model_dump(exclude_none=True)
    if "name_en" in changes:
        other = await find_by_name(db, changes["name_en"], category.parent_id)
        if other and other.id != category.id:
            raise duplicate_category()
    for name, value in changes.items():
        setattr(category, name, value)
    record_event(
        db,
        "category.updated",
        actor_user_id=admin_id,
        target_type="category",
        target_id=str(category.id),
        details={"fields": sorted(changes)},
    )
    return category


async def require_usable_subcategory(db: AsyncSession, subcategory_id: uuid.UUID) -> None:
    parent = aliased(Category)
    query = (
        select(Category.id)
        .join(parent, parent.id == Category.parent_id)
        .where(Category.id == subcategory_id, Category.is_active, parent.is_active)
    )
    if (await db.execute(query)).first() is None:
        raise AppError("invalid_category", "Choose an active subcategory.", 422)
