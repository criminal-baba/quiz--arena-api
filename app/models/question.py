import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class Difficulty(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class QuestionKind(StrEnum):
    NORMAL = "normal"
    CURRENT = "current"
    IMPORTANT = "important"


class QuestionStatus(StrEnum):
    ACTIVE = "active"
    RETIRED = "retired"
    PENDING = "pending"
    REJECTED = "rejected"


class DuplicateStatus(StrEnum):
    OPEN = "open"
    DISMISSED = "dismissed"
    CONFIRMED = "confirmed"


class RepeatMode(StrEnum):
    ONCE = "once"
    ONCE_PER_PLAYER = "once_per_player"


class Category(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("parent_id", "name_en", postgresql_nulls_not_distinct=True),)

    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT")
    )
    name_en: Mapped[str] = mapped_column(String(80))
    name_bn: Mapped[str] = mapped_column(String(80))
    is_active: Mapped[bool] = mapped_column(server_default=true())


class Question(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint("difficulty IN ('easy', 'medium', 'hard')", name="difficulty_valid"),
        CheckConstraint(
            "status IN ('active', 'retired', 'pending', 'rejected')", name="status_valid"
        ),
        CheckConstraint("kind IN ('normal', 'current', 'important')", name="kind_valid"),
        CheckConstraint("(kind = 'current') = (expires_on IS NOT NULL)", name="expiry_for_current"),
        CheckConstraint("correct_index BETWEEN 0 AND 3", name="correct_index_valid"),
        CheckConstraint(
            "jsonb_array_length(options_en) = 4 AND jsonb_array_length(options_bn) = 4",
            name="four_options",
        ),
        Index(
            "ix_questions_fresh",
            "subcategory_id",
            "difficulty",
            "shuffle_key",
            postgresql_where=text("status = 'active' AND used_at IS NULL"),
        ),
        Index(
            "ix_questions_used",
            "subcategory_id",
            "difficulty",
            "shuffle_key",
            postgresql_where=text("status = 'active' AND used_at IS NOT NULL"),
        ),
        Index(
            "ix_questions_important",
            "subcategory_id",
            "difficulty",
            "shuffle_key",
            postgresql_where=text("status = 'active' AND kind = 'important'"),
        ),
        Index(
            "ix_questions_reserved",
            "reserved_round_id",
            postgresql_where=text("reserved_round_id IS NOT NULL"),
        ),
        Index(
            "ix_questions_search_text",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
    )

    subcategory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), index=True
    )
    difficulty: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(10), server_default="normal")
    expires_on: Mapped[date | None] = mapped_column(Date)
    admin_pick: Mapped[bool] = mapped_column(server_default=false())
    text_en: Mapped[str] = mapped_column(String(500))
    text_bn: Mapped[str] = mapped_column(String(500))
    options_en: Mapped[list[str]] = mapped_column(JSONB)
    options_bn: Mapped[list[str]] = mapped_column(JSONB)
    correct_index: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(String(8), server_default="active", index=True)
    is_sample: Mapped[bool] = mapped_column(server_default=false())
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    search_text: Mapped[str] = mapped_column(String(500))
    answer_key: Mapped[str] = mapped_column(String(200))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    proposed_changes: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    proposed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reserved_round_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("rounds.id", ondelete="SET NULL")
    )
    shuffle_key: Mapped[float] = mapped_column(Float, server_default=func.random())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class QuestionDuplicate(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "question_duplicates"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'dismissed', 'confirmed')", name="status_valid"),
        UniqueConstraint("question_id", "other_id"),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"))
    other_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), index=True
    )
    similarity: Mapped[float] = mapped_column(Float)
    same_answer: Mapped[bool]
    status: Mapped[str] = mapped_column(String(10), server_default="open", index=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )


class QuestionExposure(Base):
    __tablename__ = "question_exposures"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    round_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rounds.id", ondelete="CASCADE"))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GameSettings(Base):
    __tablename__ = "game_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("repeat_mode IN ('once', 'once_per_player')", name="repeat_mode_valid"),
        CheckConstraint("admin_pick_slots BETWEEN 0 AND 15", name="pick_slots_valid"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    repeat_mode: Mapped[str] = mapped_column(String(16), server_default="once")
    admin_pick_slots: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    private_games_per_day: Mapped[int] = mapped_column(server_default="100")
    low_stock_days: Mapped[int] = mapped_column(server_default="14")
    low_stock_minimum: Mapped[int] = mapped_column(server_default="30")
    busy_games_per_day: Mapped[int] = mapped_column(server_default="50")
    maintenance: Mapped[bool] = mapped_column(server_default=false())
    maintenance_en: Mapped[str | None] = mapped_column(String(300))
    maintenance_bn: Mapped[str | None] = mapped_column(String(300))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
