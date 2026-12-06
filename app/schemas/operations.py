import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    StringConstraints,
    model_validator,
)

from app.models.notice import AnnouncementState
from app.schemas.auth import RequestModel

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Message = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


class MaintenanceIn(RequestModel):
    on: bool
    message_en: Message | None = None
    message_bn: Message | None = None

    @model_validator(mode="after")
    def both_languages(self) -> Self:
        if bool(self.message_en) != bool(self.message_bn):
            raise ValueError("write the message in both English and Bangla, or leave it out")
        return self


class MaintenanceNoticeOut(BaseModel):
    on: bool
    message_en: str | None
    message_bn: str | None


class MaintenanceOut(MaintenanceNoticeOut):
    running_games: int
    ready_games: int
    waiting_players: int


class MaintenanceChangeOut(MaintenanceOut):
    cancelled_rooms: int


class AnnouncementIn(RequestModel):
    title_en: Title
    title_bn: Title
    body_en: Body
    body_bn: Body
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime


class AnnouncementUpdate(RequestModel):
    title_en: Title | None = None
    title_bn: Title | None = None
    body_en: Body | None = None
    body_bn: Body | None = None
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None


class NoticeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title_en: str
    title_bn: str
    body_en: str
    body_bn: str
    starts_at: datetime
    ends_at: datetime


class AnnouncementOut(NoticeOut):
    created_at: datetime
    updated_at: datetime
    state: AnnouncementState


class AnnouncementPage(BaseModel):
    items: list[AnnouncementOut]
    total: int


class NoticesOut(BaseModel):
    maintenance: MaintenanceNoticeOut
    announcements: list[NoticeOut]
