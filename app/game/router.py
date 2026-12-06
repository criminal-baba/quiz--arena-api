import uuid
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import DbDep, PlayerDep
from app.core.errors import AppError
from app.models import (
    Answer,
    Registration,
    RegistrationStatus,
    Result,
    Round,
    RoundQuestion,
    RoundStatus,
    User,
)
from app.rooms import service as rooms
from app.rooms.rules import (
    PENALTY_PER_WRONG,
    POINTS_PER_CORRECT,
    QUESTIONS_PER_GAME,
)
from app.schemas.game import (
    DrawOut,
    HistoryItem,
    HistoryOut,
    ResultRow,
    ResultsOut,
    ReviewItem,
    ReviewOut,
)

router = APIRouter(tags=["results"])


async def _finished_room_for(db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID) -> Round:
    room = await db.get(Round, room_id)
    if room is None or await rooms.seat_of(db, room_id, user_id) is None:
        raise rooms.room_not_found()
    if room.status != RoundStatus.FINISHED:
        raise AppError("not_finished", "Results appear after the game ends.", 409)
    return room


def _draw_details(room: Round) -> DrawOut | None:
    if not (room.draw_commitment and room.draw_seed and room.results_fingerprint):
        return None
    return DrawOut(
        fairness_code=room.draw_commitment,
        secret_key=room.draw_seed,
        results_fingerprint=room.results_fingerprint,
    )


def _unanswered(result: Result) -> int | None:
    if result.wrong_count is None:
        return None
    return QUESTIONS_PER_GAME - result.correct_count - result.wrong_count


def _question_points(answer: Answer | None, wrong_answers_cost: bool) -> int:
    if answer is None:
        return 0
    if answer.is_correct:
        return POINTS_PER_CORRECT
    return -PENALTY_PER_WRONG if wrong_answers_cost else 0


@router.get("/rooms/{room_id}/results", response_model=ResultsOut)
async def results(room_id: uuid.UUID, context: PlayerDep, db: DbDep) -> ResultsOut:
    user_id = context.user.id
    room = await _finished_room_for(db, room_id, user_id)
    rows = await db.execute(
        select(Result, User)
        .join(User, User.id == Result.user_id)
        .where(Result.round_id == room_id)
        .order_by(Result.rank)
    )
    return ResultsOut(
        room_id=room.id,
        size=room.size,
        winner_places=room.winner_places,
        has_bots=room.has_bots,
        results=[
            ResultRow(
                rank=result.rank,
                display_name=player.display_name,
                correct_count=result.correct_count,
                score=result.score,
                total_time_ms=result.total_time_ms,
                is_winner=result.is_winner,
                is_you=player.id == user_id,
                is_bot=player.is_bot,
                entry_id=result.entry_id,
                wrong_count=result.wrong_count,
                unanswered_count=_unanswered(result),
                draw_number=result.draw_number,
                decided_by_draw=result.decided_by_draw,
            )
            for result, player in rows
        ],
        draw=_draw_details(room),
    )


@router.get("/rooms/{room_id}/review", response_model=ReviewOut)
async def review(room_id: uuid.UUID, context: PlayerDep, db: DbDep) -> ReviewOut:
    user_id = context.user.id
    await _finished_room_for(db, room_id, user_id)
    mine = await db.execute(
        select(Result.wrong_count).where(Result.round_id == room_id, Result.user_id == user_id)
    )
    wrong_answers_cost = mine.scalar_one_or_none() is not None
    rows = await db.execute(
        select(RoundQuestion, Answer)
        .outerjoin(
            Answer,
            and_(
                Answer.round_id == RoundQuestion.round_id,
                Answer.position == RoundQuestion.position,
                Answer.user_id == user_id,
            ),
        )
        .where(RoundQuestion.round_id == room_id)
        .order_by(RoundQuestion.position)
    )
    return ReviewOut(
        room_id=room_id,
        questions=[
            ReviewItem(
                position=item.position,
                text_en=item.text_en,
                text_bn=item.text_bn,
                options_en=item.options_en,
                options_bn=item.options_bn,
                correct_index=item.correct_index,
                your_choice=answer.choice if answer else None,
                is_correct=bool(answer and answer.is_correct),
                elapsed_ms=answer.elapsed_ms if answer else None,
                points=_question_points(answer, wrong_answers_cost),
            )
            for item, answer in rows
        ],
    )


@router.get("/me/history", response_model=HistoryOut)
async def history(
    context: PlayerDep,
    db: DbDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> HistoryOut:
    user_id = context.user.id
    rows = await db.execute(
        select(Round, Result)
        .join(Registration, Registration.round_id == Round.id)
        .outerjoin(Result, and_(Result.round_id == Round.id, Result.user_id == user_id))
        .where(
            Registration.user_id == user_id,
            Registration.status.in_([RegistrationStatus.JOINED, RegistrationStatus.REFUNDED]),
            Round.status.in_([RoundStatus.FINISHED, RoundStatus.CANCELLED]),
        )
        .order_by(Registration.joined_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return HistoryOut(
        items=[
            HistoryItem(
                room_id=room.id,
                size=room.size,
                status=room.status,
                entry_fee=room.entry_fee,
                ended_at=room.finished_at or room.cancelled_at,
                cancel_reason=room.cancel_reason,
                rank=result.rank if result else None,
                score=result.score if result else None,
                correct_count=result.correct_count if result else None,
                total_time_ms=result.total_time_ms if result else None,
                is_winner=result.is_winner if result else None,
            )
            for room, result in rows
        ]
    )
