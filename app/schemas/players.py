import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, StringConstraints

from app.schemas.auth import PhoneInput, RequestModel
from app.schemas.coins import CoinEntryOut


class PlayerOut(BaseModel):
    id: uuid.UUID
    display_name: str
    phone: str | None
    email: str | None
    is_active: bool
    joined_at: datetime
    last_active_at: datetime | None
    games_played: int
    wins: int
    losses: int
    play_seconds: int
    coins_spent: int
    coin_balance: int


class PlayerPage(BaseModel):
    items: list[PlayerOut]
    total: int


class PlayerGameOut(BaseModel):
    room_id: uuid.UUID
    size: int
    is_private: bool
    finished_at: datetime | None
    rank: int
    score: int
    correct_count: int
    is_winner: bool


class PlayerDetailOut(PlayerOut):
    recent_games: list[PlayerGameOut]
    coin_entries: list[CoinEntryOut] | None


class PlayerSummaryOut(BaseModel):
    total: int
    deactivated: int
    joined_last_day: int
    joined_last_7_days: int
    active_last_day: int
    active_last_7_days: int


class PlayerStatusIn(RequestModel):
    is_active: bool
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class PlayerLookupIn(RequestModel):
    phone: PhoneInput
