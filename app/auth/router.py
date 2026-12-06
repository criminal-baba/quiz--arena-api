from fastapi import APIRouter, Depends, Request, Response, status

from app.auth import service
from app.auth.otp import OtpChallenges, OtpPurpose
from app.auth.web import issue_csrf_token, sign_in, sign_out
from app.core.deps import (
    ClientIpDep,
    DbDep,
    PlayerDep,
    ResourcesDep,
    limit_auth_requests,
)
from app.models import SessionKind
from app.schemas.auth import (
    CsrfOut,
    ForgotPasswordIn,
    ForgotPasswordOut,
    LoginIn,
    OtpSendIn,
    OtpVerifyIn,
    RegisterIn,
    RegistrationOut,
    ResetPasswordIn,
    SessionOut,
    UserOut,
)

router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(limit_auth_requests)])
me_router = APIRouter(tags=["me"])


@router.get("/csrf", response_model=CsrfOut)
async def csrf(request: Request, response: Response, resources: ResourcesDep) -> CsrfOut:
    token = issue_csrf_token(request, response, resources, SessionKind.PLAYER)
    return CsrfOut(csrf_token=token)


@router.post("/register", response_model=RegistrationOut, status_code=status.HTTP_202_ACCEPTED)
async def register(
    data: RegisterIn, db: DbDep, resources: ResourcesDep, ip_address: ClientIpDep
) -> RegistrationOut:
    await resources.bot_check.verify(data.bot_check_token, ip_address)
    registration_id = await service.start_registration(resources, db, data)
    return RegistrationOut(
        registration_id=registration_id, expires_in=resources.settings.otp_ttl_seconds
    )


@router.post("/otp/send", status_code=status.HTTP_204_NO_CONTENT)
async def resend_code(data: OtpSendIn, resources: ResourcesDep) -> None:
    await OtpChallenges(resources).resend(OtpPurpose.REGISTRATION, data.registration_id)


@router.post("/otp/verify", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def verify_code(
    data: OtpVerifyIn, db: DbDep, resources: ResourcesDep, ip_address: ClientIpDep
) -> UserOut:
    user = await service.complete_registration(
        resources, db, data.registration_id, data.code, ip_address
    )
    return UserOut.model_validate(user)


@router.post("/login", response_model=SessionOut)
async def login(
    data: LoginIn,
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> SessionOut:
    await resources.bot_check.verify(data.bot_check_token, ip_address)
    user = await service.authenticate_player(resources, db, data.phone, data.password, ip_address)
    csrf_token = await sign_in(
        request, response, db, resources, user, SessionKind.PLAYER, ip_address
    )
    return SessionOut(user=UserOut.model_validate(user), csrf_token=csrf_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> None:
    await sign_out(request, response, db, resources, SessionKind.PLAYER, ip_address)


@router.post(
    "/password/forgot",
    response_model=ForgotPasswordOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def forgot_password(
    data: ForgotPasswordIn, db: DbDep, resources: ResourcesDep, ip_address: ClientIpDep
) -> ForgotPasswordOut:
    await resources.bot_check.verify(data.bot_check_token, ip_address)
    reset_id = await service.start_password_reset(resources, db, data.phone)
    return ForgotPasswordOut(reset_id=reset_id, expires_in=resources.settings.otp_ttl_seconds)


@router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(
    data: ResetPasswordIn, db: DbDep, resources: ResourcesDep, ip_address: ClientIpDep
) -> None:
    await service.finish_password_reset(
        resources, db, data.reset_id, data.code, data.new_password, ip_address
    )


@me_router.get("/me", response_model=UserOut)
async def me(context: PlayerDep) -> UserOut:
    return UserOut.model_validate(context.user)
