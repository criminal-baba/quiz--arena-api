from typing import Protocol

import structlog

log = structlog.get_logger()


class OtpProvider(Protocol):
    async def send(self, phone: str, message: str) -> None: ...


class ConsoleOtpProvider:
    async def send(self, phone: str, message: str) -> None:
        log.warning("console_otp_message", phone=phone, message=message)
