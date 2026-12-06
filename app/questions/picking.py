import random
import uuid
from collections.abc import Sequence

import structlog
from sqlalchemy import ColumnElement, Select, String, column, func, select, true, union_all, values
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import AppError
from app.models import Category, Difficulty, Question, Registration, RegistrationStatus, Round, User
from app.questions import eligibility, game_settings, mix
from app.rooms.rules import QUESTIONS_PER_GAME

PICK_LOCK = 7_301_001
FIRST_CHOICE = 0
REPEAT = 1

log = structlog.get_logger()
_dice = random.SystemRandom()


async def lock_picking(db: AsyncSession) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(PICK_LOCK)))


async def players_in(db: AsyncSession, round_id: uuid.UUID) -> list[uuid.UUID]:
    query = (
        select(Registration.user_id)
        .join(User, User.id == Registration.user_id)
        .where(
            Registration.round_id == round_id,
            Registration.status == RegistrationStatus.JOINED,
            User.is_bot.is_(False),
        )
    )
    return list((await db.execute(query)).scalars())


def _per_bucket(
    conditions: Sequence[ColumnElement[bool]], pick_only: bool
) -> Select[uuid.UUID, uuid.UUID, uuid.UUID, str, bool, bool]:
    child, parent = aliased(Category), aliased(Category)
    levels = values(column("difficulty", String), name="levels").data(
        [(level.value,) for level in Difficulty]
    )
    start = _dice.random()

    def branch(side: ColumnElement[bool]) -> Select[uuid.UUID, bool, bool]:
        query = (
            select(
                Question.id,
                Question.admin_pick,
                Question.used_at.is_not(None).label("used"),
            )
            .where(
                Question.subcategory_id == child.id,
                Question.difficulty == levels.c.difficulty,
                side,
                *conditions,
            )
            .order_by(Question.shuffle_key)
            .limit(QUESTIONS_PER_GAME)
            .correlate(child, levels)
        )
        if pick_only:
            query = query.where(Question.admin_pick)
        return query

    found = union_all(
        branch(Question.shuffle_key >= start), branch(Question.shuffle_key < start)
    ).lateral("found")
    return (
        select(
            found.c.id,
            parent.id,
            child.id,
            levels.c.difficulty,
            found.c.admin_pick,
            found.c.used,
        )
        .select_from(child)
        .join(parent, parent.id == child.parent_id)
        .join(levels, true())
        .join(found, true())
        .where(child.is_active, parent.is_active)
    )


async def _candidates(
    db: AsyncSession,
    conditions: Sequence[ColumnElement[bool]],
    *,
    repeat_tier: int,
    pick_only: bool = False,
) -> list[mix.Candidate]:
    rows = await db.execute(_per_bucket(conditions, pick_only))
    taken: dict[tuple[uuid.UUID, str], int] = {}
    candidates: list[mix.Candidate] = []
    for question_id, category_id, subcategory_id, difficulty, is_pick, used in rows:
        bucket = (subcategory_id, difficulty)
        if taken.get(bucket, 0) >= QUESTIONS_PER_GAME:
            continue
        taken[bucket] = taken.get(bucket, 0) + 1
        candidates.append(
            mix.Candidate(
                question_id,
                category_id,
                subcategory_id,
                difficulty,
                tier=repeat_tier if used else FIRST_CHOICE,
                is_pick=is_pick,
            )
        )
    return candidates


async def pick_for_room(db: AsyncSession, room: Round, allow_samples: bool) -> list[Question]:
    await lock_picking(db)
    rules = await game_settings.load(db)
    players = await players_in(db, room.id)
    common = [*eligibility.usable(allow_samples), eligibility.free_for(room.id)]
    fresh = [*common, eligibility.fresh()]
    important = [*common, eligibility.reusable("once", players)]
    pools = [
        await _candidates(db, fresh, repeat_tier=FIRST_CHOICE),
        await _candidates(db, important, repeat_tier=FIRST_CHOICE),
    ]
    if rules.repeat_mode == "once_per_player":
        repeats = [*common, eligibility.reusable(rules.repeat_mode, players)]
        pools.append(await _candidates(db, repeats, repeat_tier=REPEAT))
    if rules.admin_pick_slots:
        pools.append(await _candidates(db, fresh, repeat_tier=FIRST_CHOICE, pick_only=True))
    unique: dict[uuid.UUID, mix.Candidate] = {}
    for pool in pools:
        for item in pool:
            unique.setdefault(item.id, item)
    selection = mix.choose(list(unique.values()), QUESTIONS_PER_GAME, rules.admin_pick_slots)
    if len(selection.ids) < QUESTIONS_PER_GAME:
        return []
    if selection.relaxed:
        log.warning("question_mix_relaxed", round_id=str(room.id))
    return await _in_order(db, selection.ids)


async def _in_order(db: AsyncSession, question_ids: list[uuid.UUID]) -> list[Question]:
    rows = await db.execute(select(Question).where(Question.id.in_(question_ids)))
    found = {question.id: question for question in rows.scalars()}
    return [found[question_id] for question_id in question_ids]


async def load_chosen(
    db: AsyncSession, room: Round, question_ids: list[uuid.UUID], allow_samples: bool
) -> list[Question]:
    await lock_picking(db)
    mode = (await game_settings.load(db)).repeat_mode
    query = select(Question).where(
        Question.id.in_(question_ids),
        *eligibility.usable(allow_samples),
        eligibility.in_active_category(),
        eligibility.free_for(room.id),
        eligibility.fresh() | eligibility.reusable(mode, []),
    )
    found = {question.id: question for question in (await db.execute(query)).scalars()}
    if len(found) != len(set(question_ids)) or len(found) != len(question_ids):
        raise AppError(
            "invalid_question_set",
            "Every question must be usable, not already used, and listed once.",
            422,
        )
    return [found[question_id] for question_id in question_ids]
