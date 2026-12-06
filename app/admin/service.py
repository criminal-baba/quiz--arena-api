import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NoReturn, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import totp
from app.admin.audit import record_event
from app.auth.sessions import revoke_user_sessions
from app.auth.throttle import clear_login_attempts, count_login_attempt
from app.core.errors import AppError, invalid_code, invalid_credentials
from app.core.resources import Resources
from app.core.security import PasswordService, hash_token, new_token, same_text, sign
from app.models import STAFF_ROLES, SessionKind, User, UserRole
from app.schemas.admin import AdminLoginIn

SETUP_TTL_SECONDS = 600
SETUP_MAX_ATTEMPTS = 5
MIN_ADMIN_PASSWORD_LENGTH = 12
USERNAME_PATTERN = re.compile(r"[a-z0-9_.-]{3,32}")


@dataclass
class AdminLoginResult:
    user: User
    setup_token: str | None = None


def normalize_username(username: str) -> str:
    return username.strip().lower()


async def find_admin(db: AsyncSession, username: str) -> User | None:
    query = select(User).where(
        User.username == normalize_username(username), User.role.in_(STAFF_ROLES)
    )
    return (await db.execute(query)).scalar_one_or_none()


async def check_admin_login(
    resources: Resources, db: AsyncSession, data: AdminLoginIn, ip_address: str | None
) -> AdminLoginResult:
    identifier = normalize_username(data.username)
    await count_login_attempt(resources, SessionKind.ADMIN, identifier, ip_address)
    user = await find_admin(db, identifier)
    password_ok = await resources.passwords.verify(
        user.password_hash if user else None, data.password
    )
    if user is None or not password_ok or not user.is_active:
        await _reject_login(db, user, ip_address)

    if resources.passwords.needs_rehash(user.password_hash):
        user.password_hash = await resources.passwords.hash(data.password)

    if user.totp_enabled_at is None:
        await db.commit()
        return AdminLoginResult(user, setup_token=await _start_setup(resources, user))

    secret = resources.secret_box.open(cast(str, user.totp_secret_encrypted))
    step = totp.matching_step(secret, data.totp_code) if data.totp_code else None
    if step is None or not await totp.claim_step(db, user.id, step):
        await _reject_login(db, user, ip_address)

    await clear_login_attempts(resources, SessionKind.ADMIN, identifier, ip_address)
    return AdminLoginResult(user)


async def _reject_login(db: AsyncSession, user: User | None, ip_address: str | None) -> NoReturn:
    target_id = str(user.id) if user else None
    await db.rollback()
    record_event(
        db,
        "admin.login_failed",
        target_type="user" if target_id else None,
        target_id=target_id,
        ip_address=ip_address,
    )
    await db.commit()
    raise invalid_credentials()


async def begin_totp_setup(
    resources: Resources, db: AsyncSession, setup_token: str
) -> tuple[str, str]:
    key = _setup_key(setup_token)
    payload = await _load_setup(resources, key)
    user = await db.get(User, uuid.UUID(payload["user_id"]))
    if user is None or user.totp_enabled_at is not None or user.username is None:
        raise _setup_expired()
    if payload["sealed_secret"] is None:
        payload["sealed_secret"] = resources.secret_box.seal(totp.new_secret())
        if not await resources.redis.set(key, json.dumps(payload), keepttl=True, xx=True):
            raise _setup_expired()
    secret = resources.secret_box.open(payload["sealed_secret"])
    return secret, totp.provisioning_uri(secret, user.username)


async def confirm_totp_setup(
    resources: Resources,
    db: AsyncSession,
    setup_token: str,
    code: str,
    ip_address: str | None,
) -> User:
    key = _setup_key(setup_token)
    payload = await _load_setup(resources, key)
    attempts_key = f"{key}:attempts"
    async with resources.redis.pipeline(transaction=True) as pipe:
        pipe.incr(attempts_key)
        pipe.expire(attempts_key, SETUP_TTL_SECONDS)
        attempts, _ = await pipe.execute()
    if attempts > SETUP_MAX_ATTEMPTS:
        await resources.redis.delete(key)
        raise _setup_expired()
    if payload["sealed_secret"] is None:
        raise _setup_expired()

    step = totp.matching_step(resources.secret_box.open(payload["sealed_secret"]), code)
    if step is None:
        raise invalid_code()

    user = await db.get(User, uuid.UUID(payload["user_id"]), with_for_update=True)
    if (
        user is None
        or not user.is_active
        or user.totp_enabled_at is not None
        or not same_text(payload["fingerprint"], _fingerprint(resources, user))
    ):
        raise _setup_expired()
    if await resources.redis.delete(key) != 1:
        raise _setup_expired()

    user.totp_secret_encrypted = payload["sealed_secret"]
    user.totp_enabled_at = datetime.now(UTC)
    user.totp_last_step = step
    record_event(db, "admin.totp_enabled", actor_user_id=user.id, ip_address=ip_address)
    if user.username:
        await clear_login_attempts(resources, SessionKind.ADMIN, user.username, ip_address)
    return user


async def add_staff_account(
    db: AsyncSession,
    passwords: PasswordService,
    *,
    username: str,
    display_name: str,
    password: str,
    role: UserRole,
    must_change_password: bool,
) -> User:
    username = normalize_username(username)
    if not USERNAME_PATTERN.fullmatch(username):
        raise AppError("invalid_username", "Use 3 to 32 letters, digits, dot, dash or underscore.")
    check_admin_password(password)
    if await find_admin(db, username):
        raise AppError("account_exists", "That username is already in use.", 409)
    user = User(
        id=uuid.uuid4(),
        role=role,
        username=username,
        display_name=display_name.strip() or username,
        password_hash=await passwords.hash(password),
        must_change_password=must_change_password,
    )
    db.add(user)
    await db.flush()
    return user


async def create_super_admin(
    db: AsyncSession,
    passwords: PasswordService,
    username: str,
    display_name: str,
    password: str,
) -> User:
    user = await add_staff_account(
        db,
        passwords,
        username=username,
        display_name=display_name,
        password=password,
        role=UserRole.SUPER_ADMIN,
        must_change_password=False,
    )
    record_event(db, "admin.created", target_type="user", target_id=str(user.id))
    await db.commit()
    return user


async def reset_admin(
    db: AsyncSession, passwords: PasswordService, username: str, password: str
) -> User:
    user = await find_admin(db, username)
    if user is None:
        raise AppError("not_found", "No admin has that username.", 404)
    await replace_credentials(db, passwords, user, password)
    record_event(db, "admin.reset", target_type="user", target_id=str(user.id))
    await db.commit()
    return user


async def replace_credentials(
    db: AsyncSession, passwords: PasswordService, user: User, password: str
) -> None:
    check_admin_password(password)
    user.password_hash = await passwords.hash(password)
    user.totp_secret_encrypted = None
    user.totp_enabled_at = None
    user.totp_last_step = None
    await revoke_user_sessions(db, user.id)


def check_admin_password(password: str) -> None:
    if not MIN_ADMIN_PASSWORD_LENGTH <= len(password) <= 128:
        raise AppError("weak_password", "Use 12 to 128 characters for an admin password.")


async def _start_setup(resources: Resources, user: User) -> str:
    token = new_token()
    payload = {
        "user_id": str(user.id),
        "fingerprint": _fingerprint(resources, user),
        "sealed_secret": None,
    }
    await resources.redis.set(_setup_key(token), json.dumps(payload), ex=SETUP_TTL_SECONDS)
    return token


async def _load_setup(resources: Resources, key: str) -> dict[str, Any]:
    stored = await resources.redis.get(key)
    if stored is None:
        raise _setup_expired()
    payload: dict[str, Any] = json.loads(stored)
    return payload


def _fingerprint(resources: Resources, user: User) -> str:
    return sign(resources.secret, "totp_setup", str(user.id), user.password_hash)


def _setup_key(setup_token: str) -> str:
    return f"totp_setup:{hash_token(setup_token)}"


def _setup_expired() -> AppError:
    return AppError("setup_expired", "Sign in again to set up two-factor codes.", 401)
