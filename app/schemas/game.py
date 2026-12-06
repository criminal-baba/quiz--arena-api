import uuid
from datetime import datetime

from pydantic import BaseModel


class ResultRow(BaseModel):
    rank: int
    display_name: str
    correct_count: int
    score: int
    total_time_ms: int
    is_winner: bool
    is_you: bool
    is_bot: bool
    entry_id: uuid.UUID | None
    wrong_count: int | None
    unanswered_count: int | None
    draw_number: str | None
    decided_by_draw: bool


class DrawOut(BaseModel):
    fairness_code: str
    secret_key: str
    results_fingerprint: str


class ResultsOut(BaseModel):
    room_id: uuid.UUID
    size: int
    winner_places: int
    has_bots: bool
    results: list[ResultRow]
    draw: DrawOut | None


class ReviewItem(BaseModel):
    position: int
    text_en: str
    text_bn: str
    options_en: list[str]
    options_bn: list[str]
    correct_index: int
    your_choice: int | None
    is_correct: bool
    elapsed_ms: int | None
    points: int


class ReviewOut(BaseModel):
    room_id: uuid.UUID
    questions: list[ReviewItem]


class HistoryItem(BaseModel):
    room_id: uuid.UUID
    size: int
    status: str
    entry_fee: int
    ended_at: datetime | None
    cancel_reason: str | None
    rank: int | None
    score: int | None
    correct_count: int | None
    total_time_ms: int | None
    is_winner: bool | None


class HistoryOut(BaseModel):
    items: list[HistoryItem]
