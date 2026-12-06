import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class RoundStatus(StrEnum):
    OPEN = "open"
    READY = "ready"
    RUNNING = "running"
    FINISHED = "finished"
    CANCELLED = "cancelled"


ACTIVE_ROUND_STATUSES = (RoundStatus.OPEN, RoundStatus.READY, RoundStatus.RUNNING)


class RegistrationStatus(StrEnum):
    JOINED = "joined"
    LEFT = "left"
    REFUNDED = "refunded"
    REMOVED = "removed"


class Round(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "rounds"
    __table_args__ = (
        CheckConstraint("size BETWEEN 2 AND 100", name="size_valid"),
        CheckConstraint("is_private OR size IN (5, 10, 20, 50, 100)", name="public_size_valid"),
        CheckConstraint(
            "winner_places BETWEEN 1 AND "
            "GREATEST(1, CASE WHEN size >= 50 THEN size * 48 / 100 ELSE size * 40 / 100 END)",
            name="winner_places_valid",
        ),
        CheckConstraint(
            "NOT is_private OR "
            "(invite_code IS NOT NULL AND created_by IS NOT NULL AND NOT auto_managed)",
            name="private_room_complete",
        ),
        CheckConstraint(
            "status IN ('open', 'ready', 'running', 'finished', 'cancelled')",
            name="status_valid",
        ),
        CheckConstraint("seats_taken BETWEEN 0 AND size", name="seats_within_size"),
        CheckConstraint("entry_fee >= 0", name="entry_fee_not_negative"),
        Index(
            "uq_rounds_one_open_auto_room",
            "size",
            unique=True,
            postgresql_where=text("status = 'open' AND auto_managed"),
        ),
    )

    size: Mapped[int] = mapped_column(SmallInteger)
    winner_places: Mapped[int] = mapped_column(SmallInteger)
    is_private: Mapped[bool] = mapped_column(server_default=false())
    invite_code: Mapped[str | None] = mapped_column(String(8), unique=True)
    status: Mapped[str] = mapped_column(String(10), server_default="open", index=True)
    entry_fee: Mapped[int]
    seats_taken: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    auto_managed: Mapped[bool] = mapped_column(server_default=false())
    has_bots: Mapped[bool] = mapped_column(server_default=false())
    questions_locked: Mapped[bool] = mapped_column(server_default=false())
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    filled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(String(32))
    draw_commitment: Mapped[str | None] = mapped_column(String(64))
    draw_seed_sealed: Mapped[str | None] = mapped_column(Text)
    draw_seed: Mapped[str | None] = mapped_column(String(64))
    results_fingerprint: Mapped[str | None] = mapped_column(String(64))


class Registration(IdMixin, Base):
    __tablename__ = "registrations"
    __table_args__ = (
        CheckConstraint("status IN ('joined', 'left', 'refunded', 'removed')", name="status_valid"),
        Index(
            "uq_registrations_one_seat_per_round",
            "round_id",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'joined'"),
        ),
    )

    round_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rounds.id", ondelete="RESTRICT"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[str] = mapped_column(String(10), server_default="joined")
    fee_paid: Mapped[int]
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RoundQuestion(IdMixin, Base):
    __tablename__ = "round_questions"
    __table_args__ = (
        CheckConstraint("position BETWEEN 1 AND 15", name="position_valid"),
        CheckConstraint("correct_index BETWEEN 0 AND 3", name="correct_index_valid"),
        UniqueConstraint("round_id", "position"),
        UniqueConstraint("round_id", "question_id"),
    )

    round_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rounds.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(SmallInteger)
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="RESTRICT"), index=True
    )
    text_en: Mapped[str] = mapped_column(String(500))
    text_bn: Mapped[str] = mapped_column(String(500))
    options_en: Mapped[list[str]] = mapped_column(JSONB)
    options_bn: Mapped[list[str]] = mapped_column(JSONB)
    correct_index: Mapped[int] = mapped_column(SmallInteger)
