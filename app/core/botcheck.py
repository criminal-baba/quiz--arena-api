from typing import Protocol

import httpx
import structlog

from app.core.errors import AppError

log = structlog.get_logger()


class BotCheck(Protocol):
    async def verify(self, token: str | None, ip_address: str | None) -> None: ...


class DisabledBotCheck:
    async def verify(self, token: str | None, ip_address: str | None) -> None:
        return None


class HttpBotCheck:
    def __init__(self, verify_url: str, secret: str, client: httpx.AsyncClient) -> None:
        self.verify_url = verify_url
        self.secret = secret
        self.client = client

    async def verify(self, token: str | None, ip_address: str | None) -> None:
        if not token:
            raise self._failed()
        form = {"secret": self.secret, "response": token}
        if ip_address:
            form["remoteip"] = ip_address
        try:
            response = await self.client.post(self.verify_url, data=form)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            log.error("bot_check_unavailable", error=type(error).__name__)
            raise AppError(
                "bot_check_unavailable", "The bot check is unavailable. Try again.", 503
            ) from error
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise self._failed()

    def _failed(self) -> AppError:
        return AppError("bot_check_failed", "The bot check did not pass.", 400)
