import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models import Permission
from app.schemas.auth import BotCheckToken, ChallengeId, Code, RequestModel, SubmittedPassword


class AdminLoginIn(RequestModel):
    username: Annotated[str, Field(min_length=3, max_length=32)]
    password: SubmittedPassword
    totp_code: Code | None = None
    bot_check_token: BotCheckToken = None


class AdminOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    username: str
    display_name: str
    must_change_password: bool
    permissions: list[Permission] = Field(default_factory=list)


class AdminLoginOut(BaseModel):
    status: Literal["authenticated", "totp_setup_required"]
    admin: AdminOut | None = None
    csrf_token: str | None = None
    setup_token: str | None = None


class TotpSetupIn(RequestModel):
    setup_token: ChallengeId


class TotpSetupOut(BaseModel):
    secret: str
    provisioning_uri: str


class TotpVerifyIn(RequestModel):
    setup_token: ChallengeId
    code: Code
