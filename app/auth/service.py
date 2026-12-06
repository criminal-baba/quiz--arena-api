import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record_event
from app.auth.otp import OtpChallenges, OtpPurpose
from app.auth.phone import normalize_phone
from app.auth.sessions import revoke_user_sessions
from app.auth.throttle import clear_login_attempts, count_login_attempt
from app.core.errors import AppError, invalid_code, invalid_credentials
from app.core.resources import Resources
from app.ledger.service import grant_signup_coins
from app.models import SessionKind, User, UserRole
from app.schemas.auth import RegisterIn


def require_phone(resources: Resources, raw: str) -> str:
    phone = normalize_phone(raw, resources.settings.phone_region)
    if phone is None:
        raise AppError("invalid_phone", "Enter a valid phone number.", 422)
    return phone


async def find_player(db: AsyncSession, phone: str) -> User | None:
    query = select(User).where(User.phone == phone, User.role == UserRole.PLAYER)
    return (await db.execute(query)).scalar_one_or_none()


async def start_registration(resources: Resources, db: AsyncSession, data: RegisterIn) -> str:
    phone = require_phone(resources, data.phone)
    password_hash = await resources.passwords.hash(data.password)
    existing = await find_player(db, phone)
    return await OtpChallenges(resources).start(
        OtpPurpose.REGISTRATION,
        phone,
        {
            "display_name": data.display_name,
            "email": data.email,
            "password_hash": password_hash,
        },
        decoy=existing is not None,
    )


async def complete_registration(
    resources: Resources,
    db: AsyncSession,
    registration_id: str,
    code: str,
    ip_address: str | None,
) -> User:
    challenge = await OtpChallenges(resources).consume(
        OtpPurpose.REGISTRATION, registration_id, code
    )
    user = User(
        id=uuid.uuid4(),
        role=UserRole.PLAYER,
        phone=challenge.phone,
        email=challenge.data["email"],
        display_name=challenge.data["display_name"],
        password_hash=challenge.data["password_hash"],
        phone_verified_at=datetime.now(UTC),
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as error:
        await db.rollback()
        raise AppError("account_exists", "This phone already has an account.", 409) from error
    grant_signup_coins(db, user.id, resources.settings.signup_coins)
    record_event(db, "player.registered", actor_user_id=user.id, ip_address=ip_address)
    await db.commit()
    await db.refresh(user)
    return user


async def authenticate_player(
    resources: Resources,
    db: AsyncSession,
    raw_phone: str,
    password: str,
    ip_address: str | None,
) -> User:
    phone = normalize_phone(raw_phone, resources.settings.phone_region)
    identifier = phone or raw_phone.strip()
    await count_login_attempt(resources, SessionKind.PLAYER, identifier, ip_address)
    user = await find_player(db, phone) if phone else None
    password_ok = await resources.passwords.verify(user.password_hash if user else None, password)
    if user is None or not password_ok or not user.is_active:
        raise invalid_credentials()
    if resources.passwords.needs_rehash(user.password_hash):
        user.password_hash = await resources.passwords.hash(password)
    await clear_login_attempts(resources, SessionKind.PLAYER, identifier, ip_address)
    return user


async def start_password_reset(resources: Resources, db: AsyncSession, raw_phone: str) -> str:
    phone = require_phone(resources, raw_phone)
    user = await find_player(db, phone)
    usable = user is not None and user.is_active
    return await OtpChallenges(resources).start(
        OtpPurpose.RECOVERY,
        phone,
        {"user_id": str(user.id) if usable and user else None},
        decoy=not usable,
    )


async def finish_password_reset(
    resources: Resources,
    db: AsyncSession,
    reset_id: str,
    code: str,
    new_password: str,
    ip_address: str | None,
) -> None:
    challenge = await OtpChallenges(resources).consume(OtpPurpose.RECOVERY, reset_id, code)
    user_id = challenge.data["user_id"]
    user = await db.get(User, uuid.UUID(user_id)) if user_id else None
    if user is None or not user.is_active:
        raise invalid_code()
    user.password_hash = await resources.passwords.hash(new_password)
    await revoke_user_sessions(db, user.id)
    record_event(db, "player.password_reset", actor_user_id=user.id, ip_address=ip_address)
    await db.commit()
    await clear_login_attempts(resources, SessionKind.PLAYER, challenge.phone, ip_address)
