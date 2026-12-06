import asyncio
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.models import Category, Question
from app.questions import categories
from app.questions.importer import find_subcategory, import_questions, read_rows
from app.questions.text import content_hash
from app.schemas.questions import CategoryIn

SAMPLE_FILE = Path(__file__).with_name("sample_questions.csv")
SAMPLE_TREE = {
    ("Sample: Maths", "নমুনা: গণিত"): (
        ("Arithmetic", "পাটিগণিত"),
        ("Numbers and shapes", "সংখ্যা ও আকৃতি"),
    ),
    ("Sample: Geography", "নমুনা: ভূগোল"): (("Capitals", "রাজধানী"), ("Earth", "পৃথিবী")),
    ("Sample: Science", "নমুনা: বিজ্ঞান"): (("Space", "মহাকাশ"), ("Nature", "প্রকৃতি")),
    ("Sample: Bangladesh", "নমুনা: বাংলাদেশ"): (("Symbols", "প্রতীক"), ("History", "ইতিহাস")),
    ("Sample: Everyday", "নমুনা: দৈনন্দিন"): (("Time", "সময়"), ("Sport and language", "খেলা ও ভাষা")),
}


async def ensure_category(
    db: AsyncSession, names: tuple[str, str], parent: Category | None
) -> Category:
    name_en, name_bn = names
    parent_id = parent.id if parent else None
    found = await categories.find_by_name(db, name_en, parent_id)
    if found is not None:
        return found
    data = CategoryIn(name_en=name_en, name_bn=name_bn, parent_id=parent_id)
    return await categories.create(db, data, admin_id=None)


async def seed_sample_questions(db: AsyncSession, settings: Settings) -> int:
    if settings.environment == "production":
        raise AppError("not_allowed", "Sample questions are not allowed in production.", 403)
    for top, children in SAMPLE_TREE.items():
        parent = await ensure_category(db, top, None)
        for child in children:
            await ensure_category(db, child, parent)
    content = await asyncio.to_thread(SAMPLE_FILE.read_bytes)
    report = await import_questions(db, settings, content, actor=None, is_sample=True)
    await place_samples(db, content)
    await db.commit()
    return report.imported


async def place_samples(db: AsyncSession, content: bytes) -> None:
    for _, row in read_rows(content):
        await db.execute(
            update(Question)
            .where(Question.is_sample, Question.content_hash == content_hash(row["text_en"]))
            .values(
                subcategory_id=await find_subcategory(db, row),
                difficulty=row["difficulty"],
            )
        )
