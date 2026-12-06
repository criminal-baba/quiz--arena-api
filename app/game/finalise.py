import uuid
from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models import Answer, Registration, RegistrationStatus, Result, RoundStatus
from app.questions import usage
from app.rooms import seeds
from app.rooms.service import lock_round
from app.scoring import draw
from app.scoring.ranking import GivenAnswer, Player, rank_players


async def finalise_round(db: AsyncSession, settings: Settings, round_id: uuid.UUID) -> bool:
    room = await lock_round(db, round_id)
    if room.status != RoundStatus.RUNNING:
        return False
    given: defaultdict[uuid.UUID, list[GivenAnswer]] = defaultdict(list)
    for answer in (await db.execute(select(Answer).where(Answer.round_id == round_id))).scalars():
        given[answer.user_id].append(GivenAnswer(answer.is_correct, answer.elapsed_ms))
    seats = await db.execute(
        select(Registration).where(
            Registration.round_id == round_id,
            Registration.status == RegistrationStatus.JOINED,
        )
    )
    players = [Player(seat.id, seat.user_id, given[seat.user_id]) for seat in seats.scalars()]
    seed = (
        seeds.open_seed(settings, room.draw_seed_sealed)
        if room.draw_seed_sealed
        else draw.new_seed()
    )
    ranking = rank_players(
        players,
        room_id=room.id,
        winner_places=room.winner_places,
        window_ms=int(settings.question_seconds * 1000),
        seed=seed,
    )
    for standing in ranking.standings:
        db.add(
            Result(
                round_id=round_id,
                user_id=standing.user_id,
                correct_count=standing.correct_count,
                score=standing.score,
                total_time_ms=standing.total_time_ms,
                rank=standing.rank,
                is_winner=standing.is_winner,
                entry_id=standing.entry_id,
                wrong_count=standing.wrong_count,
                draw_number=standing.draw_number,
                decided_by_draw=standing.decided_by_draw,
            )
        )
    room.draw_seed = seed.hex()
    room.draw_seed_sealed = None
    room.results_fingerprint = ranking.fingerprint
    room.status = RoundStatus.FINISHED
    room.finished_at = datetime.now(UTC)
    await usage.release(db, round_id)
    await db.commit()
    return True
