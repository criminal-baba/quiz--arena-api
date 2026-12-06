import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.rooms.rules import (
    CUSTOM_MAX_PLAYERS,
    CUSTOM_MIN_PLAYERS,
    QUESTIONS_PER_GAME,
    max_winners,
)
from app.schemas.auth import RequestModel

RoomSize = Literal[5, 10, 20, 50, 100]
QuestionSet = Annotated[
    list[uuid.UUID], Field(min_length=QUESTIONS_PER_GAME, max_length=QUESTIONS_PER_GAME)
]


class RoomOut(BaseModel):
    id: uuid.UUID
    size: int
    status: str
    entry_fee: int
    seats_taken: int
    winner_places: int
    expires_at: datetime | None
    has_bots: bool
    joined: bool
    fairness_code: str | None = None
    is_private: bool = False
    is_host: bool = False
    invite_code: str | None = None

    @classmethod
    def build(cls, room: object, *, joined: bool, viewer_id: uuid.UUID | None = None) -> RoomOut:
        data = RoomRow.model_validate(room)
        return cls(
            **data.model_dump(exclude={"draw_commitment", "created_by", "invite_code"}),
            fairness_code=data.draw_commitment,
            is_host=data.is_private and viewer_id is not None and data.created_by == viewer_id,
            invite_code=data.invite_code if joined else None,
            joined=joined,
        )


class RoomRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    size: int
    status: str
    entry_fee: int
    seats_taken: int
    winner_places: int
    expires_at: datetime | None
    has_bots: bool
    is_private: bool
    draw_commitment: str | None = None
    invite_code: str | None = None
    created_by: uuid.UUID | None = None


class JoinOut(BaseModel):
    room: RoomOut
    balance: int


class AdminRoomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    size: int
    winner_places: int
    is_private: bool
    status: str
    entry_fee: int
    seats_taken: int
    auto_managed: bool
    has_bots: bool
    questions_locked: bool
    created_at: datetime
    expires_at: datetime | None
    filled_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None


class LiveRoomOut(AdminRoomOut):
    real_players: int
    bots: int
    question_position: int | None


class RoomSeatOut(BaseModel):
    entry_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    is_bot: bool
    status: str
    fee_paid: int
    joined_at: datetime


class AdminRoomDetailOut(LiveRoomOut):
    seats: list[RoomSeatOut]


class AdminRoomIn(RequestModel):
    size: RoomSize
    question_ids: QuestionSet | None = None


class LockQuestionsIn(RequestModel):
    question_ids: QuestionSet


class SimulatorFillIn(RequestModel):
    count: Annotated[int | None, Field(ge=1, le=100)] = None


class SimulatorFillOut(BaseModel):
    room: AdminRoomOut
    bots_added: int


class CustomRoomIn(RequestModel):
    size: Annotated[int, Field(ge=CUSTOM_MIN_PLAYERS, le=CUSTOM_MAX_PLAYERS)]
    winners: Annotated[int, Field(ge=1, le=max_winners(CUSTOM_MAX_PLAYERS))]


class InviteOut(BaseModel):
    room_id: uuid.UUID
    host_name: str
    size: int
    winner_places: int
    entry_fee: int
    seats_taken: int
    expires_at: datetime | None
    fairness_code: str | None
    joined: bool


class MemberOut(BaseModel):
    entry_id: uuid.UUID
    display_name: str
    is_you: bool
    is_host: bool


class MembersOut(BaseModel):
    players: list[MemberOut]
