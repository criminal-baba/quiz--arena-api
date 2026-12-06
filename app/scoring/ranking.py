import uuid
from collections import Counter
from dataclasses import dataclass, field

from app.rooms.rules import (
    MIN_CORRECT_TO_WIN,
    PENALTY_PER_WRONG,
    POINTS_PER_CORRECT,
    QUESTIONS_PER_GAME,
)
from app.scoring import draw

SkillKey = tuple[bool, int, int, int]


@dataclass(frozen=True)
class GivenAnswer:
    is_correct: bool
    elapsed_ms: int


@dataclass(frozen=True)
class Player:
    entry_id: uuid.UUID
    user_id: uuid.UUID
    answers: list[GivenAnswer] = field(default_factory=list)


@dataclass(frozen=True)
class Standing:
    entry_id: uuid.UUID
    user_id: uuid.UUID
    correct_count: int
    wrong_count: int
    score: int
    total_time_ms: int
    rank: int
    is_winner: bool
    draw_number: str
    decided_by_draw: bool


@dataclass(frozen=True)
class Ranking:
    standings: list[Standing]
    fingerprint: str


@dataclass(frozen=True)
class _Tally:
    player: Player
    correct: int
    wrong: int
    total_time_ms: int


def points_for(correct: int, wrong: int) -> int:
    return correct * POINTS_PER_CORRECT - wrong * PENALTY_PER_WRONG


def skill_key(correct: int, wrong: int, total_time_ms: int) -> SkillKey:
    cannot_win = correct < MIN_CORRECT_TO_WIN
    return cannot_win, -points_for(correct, wrong), -correct, total_time_ms


def is_winning_place(rank: int, correct: int, winner_places: int) -> bool:
    return correct >= MIN_CORRECT_TO_WIN and rank <= winner_places


def _tally(player: Player, window_ms: int) -> _Tally:
    correct = sum(answer.is_correct for answer in player.answers)
    answered = sum(min(answer.elapsed_ms, window_ms) for answer in player.answers)
    unanswered = QUESTIONS_PER_GAME - len(player.answers)
    return _Tally(player, correct, len(player.answers) - correct, answered + unanswered * window_ms)


def rank_players(
    players: list[Player],
    *,
    room_id: uuid.UUID,
    winner_places: int,
    window_ms: int,
    seed: bytes,
) -> Ranking:
    tallies = [_tally(player, window_ms) for player in players]
    fingerprint = draw.results_fingerprint(
        (str(item.player.entry_id), item.correct, item.wrong, item.total_time_ms)
        for item in tallies
    )
    numbers = {
        item.player.entry_id: draw.draw_number(
            seed, str(room_id), str(item.player.entry_id), fingerprint
        )
        for item in tallies
    }
    keys = {
        item.player.entry_id: skill_key(item.correct, item.wrong, item.total_time_ms)
        for item in tallies
    }
    shared = Counter(keys.values())
    ordered = sorted(
        tallies,
        key=lambda item: (keys[item.player.entry_id], numbers[item.player.entry_id]),
    )
    standings = [
        Standing(
            entry_id=item.player.entry_id,
            user_id=item.player.user_id,
            correct_count=item.correct,
            wrong_count=item.wrong,
            score=points_for(item.correct, item.wrong),
            total_time_ms=item.total_time_ms,
            rank=rank,
            is_winner=is_winning_place(rank, item.correct, winner_places),
            draw_number=numbers[item.player.entry_id],
            decided_by_draw=shared[keys[item.player.entry_id]] > 1,
        )
        for rank, item in enumerate(ordered, start=1)
    ]
    return Ranking(standings, fingerprint)
