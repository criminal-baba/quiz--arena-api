import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Category, GameSettings, Question, RepeatMode, Round
from app.questions import eligibility, game_settings, mix
from app.rooms.rules import QUESTIONS_PER_GAME
from app.schemas.stock import CategoryStock, Level, StockOut, SubcategoryStock

WINDOW_DAYS = 7
WORST_FIRST: tuple[Level, ...] = ("empty", "low", "ok")


def days_left(unused: int, used_recently: int) -> int | None:
    if used_recently == 0:
        return None
    return unused * WINDOW_DAYS // used_recently


def level_of(unused: int, remaining_days: int | None, rules: GameSettings) -> Level:
    if unused == 0:
        return "empty"
    short = remaining_days is not None and remaining_days < rules.low_stock_days
    return "low" if short or unused < rules.low_stock_minimum else "ok"


async def counts(
    db: AsyncSession, *conditions: ColumnElement[bool]
) -> Counter[tuple[uuid.UUID, str]]:
    query = (
        select(Question.subcategory_id, Question.difficulty, func.count())
        .where(Question.is_sample.is_(False), *conditions)
        .group_by(Question.subcategory_id, Question.difficulty)
    )
    return Counter({(sub, level): total for sub, level, total in await db.execute(query)})


async def report(db: AsyncSession) -> StockOut:
    rules = await game_settings.load(db)
    since = datetime.now(UTC) - timedelta(days=WINDOW_DAYS)
    unused = await counts(
        db, *eligibility.usable(False), eligibility.free_for(None), eligibility.fresh()
    )
    spent = await counts(db, Question.used_at > since)
    categories = list(
        (
            await db.execute(
                select(Category).where(Category.is_active).order_by(Category.name_en, Category.id)
            )
        ).scalars()
    )
    tree = [
        built
        for parent in categories
        if parent.parent_id is None
        and (built := build_category(parent, categories, unused, spent, rules)) is not None
    ]
    live = {child.id for category in tree for child in category.subcategories}
    by_level: Counter[str] = Counter()
    for (subcategory_id, difficulty), total in unused.items():
        if subcategory_id in live:
            by_level[difficulty] += total
    total_unused = sum(by_level.values())
    total_spent = sum(spent.values())
    played = (
        await db.execute(select(func.count()).select_from(Round).where(Round.started_at > since))
    ).scalar_one()
    games_per_day = played / WINDOW_DAYS
    remaining = days_left(total_unused, total_spent)
    level: Level = (
        "empty" if total_unused < QUESTIONS_PER_GAME else level_of(total_unused, remaining, rules)
    )
    short = level != "ok"
    return StockOut(
        repeat_mode=RepeatMode(rules.repeat_mode),
        unused=total_unused,
        games_left=total_unused // QUESTIONS_PER_GAME,
        games_with_full_mix_left=min(
            by_level[difficulty] // quota for difficulty, quota in mix.DIFFICULTY_QUOTA.items()
        ),
        games_per_day=round(games_per_day, 1),
        days_left=remaining,
        level=level,
        suggest_once_per_player=(
            rules.repeat_mode == RepeatMode.ONCE
            and short
            and games_per_day >= rules.busy_games_per_day
        ),
        categories=tree,
    )


def build_category(
    parent: Category,
    categories: list[Category],
    unused: Counter[tuple[uuid.UUID, str]],
    spent: Counter[tuple[uuid.UUID, str]],
    rules: GameSettings,
) -> CategoryStock | None:
    children: list[SubcategoryStock] = []
    for child in categories:
        if child.parent_id != parent.id:
            continue
        by_level = {level: unused[(child.id, level)] for level in mix.DIFFICULTY_QUOTA}
        total = sum(by_level.values())
        used = sum(spent[(child.id, level)] for level in mix.DIFFICULTY_QUOTA)
        remaining = days_left(total, used)
        children.append(
            SubcategoryStock(
                id=child.id,
                name_en=child.name_en,
                unused=total,
                used_last_7_days=used,
                days_left=remaining,
                level=level_of(total, remaining, rules),
                **by_level,
            )
        )
    if not children:
        return None
    total = sum(child.unused for child in children)
    used = sum(child.used_last_7_days for child in children)
    remaining = days_left(total, used)
    own = level_of(total, remaining, rules)
    worst_child = min((child.level for child in children), key=WORST_FIRST.index)
    if own == "ok" and worst_child != "ok":
        own = "low"
    return CategoryStock(
        id=parent.id,
        name_en=parent.name_en,
        unused=total,
        used_last_7_days=used,
        days_left=remaining,
        level=own,
        subcategories=children,
    )
