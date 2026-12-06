import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models import RepeatMode
from app.schemas.auth import RequestModel

Level = Literal["ok", "low", "empty"]


class GameSettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    repeat_mode: RepeatMode
    admin_pick_slots: int
    private_games_per_day: int
    low_stock_days: int
    low_stock_minimum: int
    busy_games_per_day: int
    updated_at: datetime


class GameSettingsUpdate(RequestModel):
    repeat_mode: RepeatMode | None = None
    admin_pick_slots: Annotated[int | None, Field(ge=0, le=15)] = None
    private_games_per_day: Annotated[int | None, Field(ge=0, le=100_000)] = None
    low_stock_days: Annotated[int | None, Field(ge=1, le=365)] = None
    low_stock_minimum: Annotated[int | None, Field(ge=0, le=100_000)] = None
    busy_games_per_day: Annotated[int | None, Field(ge=1, le=100_000)] = None


class SubcategoryStock(BaseModel):
    id: uuid.UUID
    name_en: str
    unused: int
    easy: int
    medium: int
    hard: int
    used_last_7_days: int
    days_left: int | None
    level: Level


class CategoryStock(BaseModel):
    id: uuid.UUID
    name_en: str
    unused: int
    used_last_7_days: int
    days_left: int | None
    level: Level
    subcategories: list[SubcategoryStock]


class StockOut(BaseModel):
    repeat_mode: RepeatMode
    unused: int
    games_left: int
    games_with_full_mix_left: int
    games_per_day: float
    days_left: int | None
    level: Level
    suggest_once_per_player: bool
    categories: list[CategoryStock]
