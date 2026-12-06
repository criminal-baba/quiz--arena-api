import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.models import Permission
from app.schemas.auth import RequestModel, SubmittedPassword

StaffName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)]
NewStaffPassword = Annotated[str, Field(min_length=1, max_length=128)]


class StaffIn(RequestModel):
    username: Annotated[str, Field(min_length=3, max_length=32)]
    display_name: StaffName = ""
    password: NewStaffPassword
    role: Literal["admin", "moderator"]


class StaffUpdateIn(RequestModel):
    is_active: bool


class StaffResetIn(RequestModel):
    password: NewStaffPassword


class ChangePasswordIn(RequestModel):
    current_password: SubmittedPassword
    new_password: NewStaffPassword


class StaffOut(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    role: str
    is_active: bool
    two_factor_set_up: bool
    must_change_password: bool
    permissions: list[Permission]
    created_at: datetime


class ActivityOut(BaseModel):
    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    actor_name: str | None
    actor_role: str | None
    action: str
    target_type: str | None
    target_id: str | None
    ip_address: str | None
    details: dict[str, object] | None
    created_at: datetime


class ActivityPage(BaseModel):
    items: list[ActivityOut]
    total: int
