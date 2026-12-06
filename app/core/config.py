from functools import lru_cache
from typing import Annotated, Literal, Self

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["development", "test", "staging", "production"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    environment: Environment = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: str
    redis_url: str

    secret_key: SecretStr
    totp_encryption_key: SecretStr

    allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    cookie_secure: bool = True
    client_ip_header: str = ""

    player_session_ttl_seconds: int = 7 * 24 * 3600
    player_session_idle_seconds: int = 24 * 3600
    admin_session_ttl_seconds: int = 8 * 3600
    admin_session_idle_seconds: int = 30 * 60

    otp_provider: Literal["console"] = "console"
    otp_ttl_seconds: int = 300
    otp_max_attempts: int = 5
    otp_resend_cooldown_seconds: int = 60
    otp_sends_per_hour: int = 5

    bot_check_enabled: bool = True
    bot_check_verify_url: str = ""
    bot_check_secret: SecretStr = SecretStr("")

    guest_login_enabled: bool = False
    test_admin_enabled: bool = False

    requests_per_minute_per_ip: int = 600
    auth_requests_per_minute_per_ip: int = 60
    login_window_seconds: int = 15 * 60
    login_attempts_per_account_and_ip: int = 5
    login_attempts_per_account: int = 20

    moderator_daily_coin_limit: int = Field(default=500, ge=0)
    current_news_max_days: int = Field(default=90, ge=1)

    signup_coins: int = Field(default=100, ge=0)
    entry_fee_coins: int = Field(default=10, ge=0)
    room_fill_timeout_seconds: int = Field(default=600, gt=0)
    joins_per_minute_per_player: int = 30

    custom_room_fill_seconds: int = Field(default=300, gt=0)
    custom_rooms_per_hour: int = 5
    invite_guesses_per_player: int = 10
    invite_guesses_per_ip: int = 40
    invite_guess_window_seconds: int = 600

    countdown_seconds: float = Field(default=10.0, ge=0)
    question_seconds: float = Field(default=5.0, gt=0)
    answer_grace_ms: int = Field(default=300, ge=0, le=2000)
    question_gap_seconds: float = Field(default=1.0, ge=0)
    runner_poll_seconds: float = Field(default=0.5, gt=0)
    runner_heartbeat_ttl_seconds: float = Field(default=10.0, gt=0)
    ready_room_timeout_seconds: int = Field(default=120, gt=0)

    phone_region: str = "BD"
    sentry_dsn: str = ""

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip().rstrip("/") for item in value.split(",") if item.strip()]
        return value

    @field_validator("secret_key")
    @classmethod
    def check_secret_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters")
        return value

    @field_validator("totp_encryption_key")
    @classmethod
    def check_totp_key(cls, value: SecretStr) -> SecretStr:
        try:
            Fernet(value.get_secret_value().encode())
        except ValueError as error:
            raise ValueError("TOTP_ENCRYPTION_KEY must be a Fernet key") from error
        return value

    @model_validator(mode="after")
    def check_deployed_safety(self) -> Self:
        if "*" in self.allowed_origins:
            raise ValueError("ALLOWED_ORIGINS cannot contain a wildcard")
        if not self.is_deployed:
            return self
        problems: list[str] = []
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true")
        if not self.allowed_origins:
            problems.append("ALLOWED_ORIGINS is required")
        if any(not origin.startswith("https://") for origin in self.allowed_origins):
            problems.append("ALLOWED_ORIGINS must use https")
        if not self.bot_check_enabled:
            problems.append("BOT_CHECK_ENABLED must be true")
        if not self.bot_check_verify_url.startswith("https://"):
            problems.append("BOT_CHECK_VERIFY_URL must be an https address")
        if not self.bot_check_secret.get_secret_value():
            problems.append("BOT_CHECK_SECRET is required")
        if self.environment == "production" and self.otp_provider == "console":
            problems.append("the console OTP provider is not allowed in production")
        if self.environment == "production" and self.guest_login_enabled:
            problems.append("GUEST_LOGIN_ENABLED must be false in production")
        if self.test_admin_enabled:
            problems.append("TEST_ADMIN_ENABLED must be false when deployed")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def is_deployed(self) -> bool:
        return self.environment in ("staging", "production")


@lru_cache
def get_settings() -> Settings:
    return Settings()
