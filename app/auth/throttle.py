from app.core.resources import Resources
from app.models import SessionKind


async def count_login_attempt(
    resources: Resources, kind: SessionKind, identifier: str, ip_address: str | None
) -> None:
    settings = resources.settings
    await resources.limiter.hit(
        f"login_pair:{kind}",
        f"{identifier}|{ip_address}",
        settings.login_attempts_per_account_and_ip,
        settings.login_window_seconds,
    )
    await resources.limiter.hit(
        f"login_account:{kind}",
        identifier,
        settings.login_attempts_per_account,
        settings.login_window_seconds,
    )


async def clear_login_attempts(
    resources: Resources, kind: SessionKind, identifier: str, ip_address: str | None
) -> None:
    await resources.limiter.reset(f"login_pair:{kind}", f"{identifier}|{ip_address}")
    await resources.limiter.reset(f"login_account:{kind}", identifier)
