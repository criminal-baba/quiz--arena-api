import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from app.schemas.auth import PhoneInput, RequestModel


class CoinEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sequence: int
    amount: int
    kind: str
    round_id: uuid.UUID | None
    room_size: int | None = None
    note: str | None
    created_at: datetime


class CoinsOut(BaseModel):
    balance: int
    entries: list[CoinEntryOut]
    next_before: int | None


class CoinChangeIn(RequestModel):
    amount: Annotated[int, Field(ge=-100_000, le=100_000)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]

    @field_validator("amount")
    @classmethod
    def not_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("amount cannot be zero")
        return value


class CoinAdjustIn(CoinChangeIn):
    phone: PhoneInput


class CoinAdjustOut(BaseModel):
    user_id: uuid.UUID
    balance: int


class CoinTotalsOut(BaseModel):
    signup_given: int
    entry_charged: int
    entry_refunded: int
    staff_added: int
    staff_removed: int
    given: int
    spent: int


class CoinDayOut(CoinTotalsOut):
    day: date


class CoinStaffOut(BaseModel):
    staff_id: uuid.UUID | None
    name: str | None
    role: str | None
    changes: int
    added: int
    removed: int


class CoinReportOut(BaseModel):
    since: date
    until: date
    totals: CoinTotalsOut
    days: list[CoinDayOut]
    staff: list[CoinStaffOut]
    held_by_players: int
