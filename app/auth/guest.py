import secrets
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request, Response, status

from app.admin.audit import record_event
from app.auth.web import sign_in
from app.core.deps import ClientIpDep, DbDep, ResourcesDep, limit_auth_requests
from app.core.security import new_token
from app.ledger.service import grant_signup_coins
from app.models import SessionKind, User, UserRole
from app.schemas.auth import SessionOut, UserOut

GUEST_PHONE_PREFIX = "guest-"

router = APIRouter(prefix="/auth", tags=["guest"], dependencies=[Depends(limit_auth_requests)])


@router.post("/guest", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def guest_login(
    request: Request,
    response: Response,
    db: DbDep,
    resources: ResourcesDep,
    ip_address: ClientIpDep,
) -> SessionOut:
    tag = secrets.token_hex(6)
    user = User(
        id=uuid.uuid4(),
        role=UserRole.PLAYER,
        phone=f"{GUEST_PHONE_PREFIX}{tag}",
        display_name=f"Guest {tag[:6].upper()}",
        password_hash=await resources.passwords.hash(new_token()),
        phone_verified_at=datetime.now(UTC),
    )
    db.add(user)
    await db.flush()
    grant_signup_coins(db, user.id, resources.settings.signup_coins)
    record_event(db, "player.guest_created", actor_user_id=user.id, ip_address=ip_address)
    csrf_token = await sign_in(
        request, response, db, resources, user, SessionKind.PLAYER, ip_address
    )
    return SessionOut(user=UserOut.model_validate(user), csrf_token=csrf_token)
