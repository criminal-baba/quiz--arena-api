from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.params import Depends as DependsParam
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import service, staff
from app.admin.access import only_admins, permissions_of, require_password_changed
from app.admin.activity import admin_router as activity_admin_router
from app.admin.staff_router import admin_router as staff_admin_router
from app.auth.web import issue_csrf_token, sign_in, sign_out
from app.core.deps import (
    AdminDep,
    ClientIpDep,
    DbDep,
    ResourcesDep,
    limit_auth_requests,
    require_admin,
)
from app.ledger.router import admin_router as ledger_admin_router
from app.models import SessionKind, User
from app.operations.router import admin_router as operations_admin_router
from app.players.router import admin_router as players_admin_router
from app.questions.router import admin_router as questions_admin_router
from app.questions.stock_router import admin_router as stock_admin_router
from app.rooms.router import admin_router as rooms_admin_router
from app.schemas.admin import (
    AdminLoginIn,
    AdminLoginOut,
    AdminOut,
    TotpSetupIn,
    TotpSetupOut,
    TotpVerifyIn,
)
from app.schemas.auth import CsrfOut
from app.schemas.staff import ChangePasswordIn

auth_router = APIRouter(
    prefix="/admin/auth", tags=["admin auth"], dependencies=[Depends(limit_auth_requests)]
)
protected_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


async def admin_out(db: AsyncSession, user: User) -> AdminOut:
    out = AdminOut.model_validate(user)
    return out.model_copy(update={"permissions": await permissions_of(db, user)})


@auth_router.get("/csrf", response_model=CsrfOut)
async def csrf(request: Request, response: Response, resources: ResourcesDep) -> CsrfOut:
    token = issue_csrf_token(request, response, resources, SessionKind.ADMIN)
    return CsrfOut(csrf_token=token)


@auth_router.post("/login", response_model=AdminLoginOut)
async def login(
    data: AdminLoginIn,
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> AdminLoginOut:
    await resources.bot_check.verify(data.bot_check_token, ip_address)
    result = await service.check_admin_login(resources, db, data, ip_address)
    if result.setup_token:
        return AdminLoginOut(status="totp_setup_required", setup_token=result.setup_token)
    csrf_token = await sign_in(
        request, response, db, resources, result.user, SessionKind.ADMIN, ip_address
    )
    return AdminLoginOut(
        status="authenticated",
        admin=await admin_out(db, result.user),
        csrf_token=csrf_token,
    )


@auth_router.post("/totp/setup", response_model=TotpSetupOut)
async def totp_setup(data: TotpSetupIn, db: DbDep, resources: ResourcesDep) -> TotpSetupOut:
    secret, uri = await service.begin_totp_setup(resources, db, data.setup_token)
    return TotpSetupOut(secret=secret, provisioning_uri=uri)


@auth_router.post("/totp/verify", response_model=AdminLoginOut)
async def totp_verify(
    data: TotpVerifyIn,
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> AdminLoginOut:
    user = await service.confirm_totp_setup(resources, db, data.setup_token, data.code, ip_address)
    csrf_token = await sign_in(
        request, response, db, resources, user, SessionKind.ADMIN, ip_address
    )
    return AdminLoginOut(
        status="authenticated", admin=await admin_out(db, user), csrf_token=csrf_token
    )


@auth_router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> None:
    await sign_out(request, response, db, resources, SessionKind.ADMIN, ip_address)


@protected_router.get("/me", response_model=AdminOut)
async def me(context: AdminDep, db: DbDep) -> AdminOut:
    return await admin_out(db, context.user)


@protected_router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    data: ChangePasswordIn,
    context: AdminDep,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> None:
    await resources.limiter.hit(
        "admin_password",
        str(context.user.id),
        resources.settings.login_attempts_per_account_and_ip,
        resources.settings.login_window_seconds,
    )
    await staff.change_own_password(
        db,
        resources.passwords,
        context.user,
        data.current_password,
        data.new_password,
        context.session.id,
        ip_address,
    )
    await db.commit()


def mount(router: APIRouter, *guards: DependsParam) -> None:
    protected_router.include_router(
        router, dependencies=[Depends(require_password_changed), *guards]
    )


mount(activity_admin_router)
mount(staff_admin_router, Depends(only_admins))
mount(questions_admin_router)
mount(stock_admin_router)
mount(rooms_admin_router, Depends(only_admins))
mount(ledger_admin_router)
mount(players_admin_router)
mount(operations_admin_router, Depends(only_admins))
