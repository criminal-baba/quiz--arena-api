import time
import uuid

import pyotp
from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import same_text
from app.models import User

STEP_SECONDS = 30
ISSUER = "Quiz Arena Admin"


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, username: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=ISSUER)


def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    current = int((time.time() if now is None else now) // STEP_SECONDS)
    totp = pyotp.TOTP(secret)
    for step in (current - 1, current, current + 1):
        if same_text(totp.at(step * STEP_SECONDS), code):
            return step
    return None


async def claim_step(db: AsyncSession, user_id: uuid.UUID, step: int) -> bool:
    result = await db.execute(
        update(User)
        .where(
            User.id == user_id,
            or_(User.totp_last_step.is_(None), User.totp_last_step < step),
        )
        .values(totp_last_step=step)
        .returning(User.id)
    )
    return result.scalar_one_or_none() is not None
