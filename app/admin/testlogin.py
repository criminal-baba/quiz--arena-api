from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request, Response

from app.admin import service, totp
from app.admin.audit import record_event
from app.admin.router import admin_out
from app.auth.web import sign_in
from app.core.deps import ClientIpDep, DbDep, ResourcesDep, limit_auth_requests
from app.core.errors import AppError
from app.core.security import new_token
from app.models import SessionKind, UserRole
from app.schemas.admin import AdminLoginOut

TEST_ADMIN_USERNAME = "testadmin"

router = APIRouter(
    prefix="/admin/auth", tags=["test admin"], dependencies=[Depends(limit_auth_requests)]
)


@router.post("/test", response_model=AdminLoginOut)
async def test_login(
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> AdminLoginOut:
    user = await service.find_admin(db, TEST_ADMIN_USERNAME)
    if user is None:
        user = await service.add_staff_account(
            db,
            resources.passwords,
            username=TEST_ADMIN_USERNAME,
            display_name="Test admin",
            password=new_token(),
            role=UserRole.SUPER_ADMIN,
            must_change_password=False,
        )
    if not user.is_active:
        raise AppError("account_disabled", "The test admin is switched off.", 403)
    if user.totp_enabled_at is None:
        user.totp_secret_encrypted = resources.secret_box.seal(totp.new_secret())
        user.totp_enabled_at = datetime.now(UTC)
    record_event(
        db,
        "admin.test_login",
        actor_user_id=user.id,
        target_type="user",
        target_id=str(user.id),
        ip_address=ip_address,
    )
    csrf_token = await sign_in(
        request, response, db, resources, user, SessionKind.ADMIN, ip_address
    )
    return AdminLoginOut(
        status="authenticated", admin=await admin_out(db, user), csrf_token=csrf_token
    )
