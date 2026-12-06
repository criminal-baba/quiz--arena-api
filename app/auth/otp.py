import json
from dataclasses import dataclass
from enum import StrEnum

from app.core.errors import AppError, invalid_code
from app.core.resources import Resources
from app.core.security import hash_token, new_numeric_code, new_token, same_text, sign


class OtpPurpose(StrEnum):
    REGISTRATION = "registration"
    RECOVERY = "recovery"


CODE_MESSAGES = {
    OtpPurpose.REGISTRATION: "Your Quiz Arena verification code is {code}.",
    OtpPurpose.RECOVERY: "Your Quiz Arena password reset code is {code}.",
}
DECOY_MESSAGES = {
    OtpPurpose.REGISTRATION: "You already have a Quiz Arena account. Sign in or reset it.",
}


@dataclass
class VerifiedChallenge:
    phone: str
    data: dict[str, str | None]


class OtpChallenges:
    def __init__(self, resources: Resources) -> None:
        self.resources = resources
        self.redis = resources.redis
        self.settings = resources.settings

    async def start(
        self,
        purpose: OtpPurpose,
        phone: str,
        data: dict[str, str | None],
        decoy: bool,
    ) -> str:
        await self._reserve_send(phone)
        challenge_id = new_token()
        code = new_numeric_code()
        payload = {
            "phone": phone,
            "data": data,
            "decoy": decoy,
            "code_hash": self._code_hash(challenge_id, code),
        }
        await self.redis.set(
            self._key(purpose, challenge_id),
            json.dumps(payload),
            ex=self.settings.otp_ttl_seconds,
        )
        await self._deliver(purpose, phone, code, decoy)
        return challenge_id

    async def resend(self, purpose: OtpPurpose, challenge_id: str) -> None:
        key = self._key(purpose, challenge_id)
        stored = await self.redis.get(key)
        if stored is None:
            raise invalid_code()
        payload = json.loads(stored)
        await self._reserve_send(payload["phone"])
        code = new_numeric_code()
        payload["code_hash"] = self._code_hash(challenge_id, code)
        updated = await self.redis.set(
            key, json.dumps(payload), ex=self.settings.otp_ttl_seconds, xx=True
        )
        if not updated:
            raise invalid_code()
        await self.redis.delete(f"{key}:attempts")
        await self._deliver(purpose, payload["phone"], code, payload["decoy"])

    async def consume(self, purpose: OtpPurpose, challenge_id: str, code: str) -> VerifiedChallenge:
        key = self._key(purpose, challenge_id)
        stored = await self.redis.get(key)
        if stored is None:
            raise invalid_code()
        attempts_key = f"{key}:attempts"
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(attempts_key)
            pipe.expire(attempts_key, self.settings.otp_ttl_seconds)
            attempts, _ = await pipe.execute()
        if attempts > self.settings.otp_max_attempts:
            await self.redis.delete(key)
            raise invalid_code()
        payload = json.loads(stored)
        matches = same_text(payload["code_hash"], self._code_hash(challenge_id, code))
        if not matches or payload["decoy"]:
            raise invalid_code()
        if await self.redis.delete(key) != 1:
            raise invalid_code()
        await self.redis.delete(attempts_key)
        return VerifiedChallenge(phone=payload["phone"], data=payload["data"])

    async def _reserve_send(self, phone: str) -> None:
        cooldown = self.settings.otp_resend_cooldown_seconds
        if cooldown > 0:
            cooldown_key = f"otp:cooldown:{hash_token(phone)}"
            if not await self.redis.set(cooldown_key, "1", ex=cooldown, nx=True):
                remaining = await self.redis.ttl(cooldown_key)
                raise AppError(
                    "rate_limited",
                    "Wait before asking for another code.",
                    429,
                    headers={"Retry-After": str(max(remaining, 1))},
                )
        await self.resources.limiter.hit("otp_hour", phone, self.settings.otp_sends_per_hour, 3600)

    async def _deliver(self, purpose: OtpPurpose, phone: str, code: str, decoy: bool) -> None:
        if not decoy:
            message = CODE_MESSAGES[purpose].format(code=code)
        elif purpose in DECOY_MESSAGES:
            message = DECOY_MESSAGES[purpose]
        else:
            return
        await self.resources.otp_provider.send(phone, message)

    def _code_hash(self, challenge_id: str, code: str) -> str:
        return sign(self.resources.secret, "otp", challenge_id, code)

    def _key(self, purpose: OtpPurpose, challenge_id: str) -> str:
        return f"otp:{purpose}:{hash_token(challenge_id)}"
