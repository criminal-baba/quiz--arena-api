import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    false,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class UserRole(StrEnum):
    PLAYER = "player"
    SUPER_ADMIN = "super_admin"
    ADMIN = "admin"
    MODERATOR = "moderator"


STAFF_ROLES = (UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.MODERATOR)


class Permission(StrEnum):
    DELETE_ACCOUNTS = "delete_accounts"
    ADJUST_COINS = "adjust_coins"


REAL_PLAYER_SQL = "role = 'player' AND NOT is_bot"


class User(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('player', 'super_admin', 'admin', 'moderator')", name="role_valid"
        ),
        CheckConstraint(
            "role <> 'player' OR is_bot OR (phone IS NOT NULL AND phone_verified_at IS NOT NULL)",
            name="player_has_verified_phone",
        ),
        CheckConstraint("role = 'player' OR username IS NOT NULL", name="staff_has_username"),
        CheckConstraint("NOT is_bot OR role = 'player'", name="bot_is_player"),
        Index("ix_users_player_joined", "created_at", postgresql_where=text(REAL_PLAYER_SQL)),
        Index("ix_users_player_active", "last_active_at", postgresql_where=text(REAL_PLAYER_SQL)),
    )

    role: Mapped[str] = mapped_column(String(16))
    phone: Mapped[str | None] = mapped_column(String(20), unique=True)
    username: Mapped[str | None] = mapped_column(String(32), unique=True)
    email: Mapped[str | None] = mapped_column(String(254))
    display_name: Mapped[str] = mapped_column(String(50))
    password_hash: Mapped[str] = mapped_column(String(255))
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(server_default=true())
    is_bot: Mapped[bool] = mapped_column(server_default=false())
    must_change_password: Mapped[bool] = mapped_column(server_default=false())
    phone_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class StaffPermission(CreatedAtMixin, Base):
    __tablename__ = "staff_permissions"
    __table_args__ = (
        CheckConstraint(
            "permission IN ('delete_accounts', 'adjust_coins')", name="permission_valid"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(32), primary_key=True)
    granted_by: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
