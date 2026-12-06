import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


Password = Annotated[str, Field(min_length=8, max_length=128)]
SubmittedPassword = Annotated[str, Field(min_length=1, max_length=128)]
PhoneInput = Annotated[str, Field(min_length=6, max_length=20)]
Code = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
ChallengeId = Annotated[str, Field(min_length=10, max_length=100)]
BotCheckToken = Annotated[str | None, Field(max_length=4096)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=50)]


class RegisterIn(RequestModel):
    phone: PhoneInput
    password: Password
    display_name: DisplayName
    email: EmailStr | None = None
    bot_check_token: BotCheckToken = None


class RegistrationOut(BaseModel):
    registration_id: str
    expires_in: int


class OtpSendIn(RequestModel):
    registration_id: ChallengeId


class OtpVerifyIn(RequestModel):
    registration_id: ChallengeId
    code: Code


class LoginIn(RequestModel):
    phone: PhoneInput
    password: SubmittedPassword
    bot_check_token: BotCheckToken = None


class ForgotPasswordIn(RequestModel):
    phone: PhoneInput
    bot_check_token: BotCheckToken = None


class ForgotPasswordOut(BaseModel):
    reset_id: str
    expires_in: int


class ResetPasswordIn(RequestModel):
    reset_id: ChallengeId
    code: Code
    new_password: Password


class CsrfOut(BaseModel):
    csrf_token: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    phone: str | None
    email: str | None
    display_name: str
    created_at: datetime


class SessionOut(BaseModel):
    user: UserOut
    csrf_token: str
