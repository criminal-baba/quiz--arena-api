import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    SmallInteger,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin


class Answer(IdMixin, Base):
    __tablename__ = "answers"
    __table_args__ = (
        CheckConstraint("position BETWEEN 1 AND 15", name="position_valid"),
        CheckConstraint("choice BETWEEN 0 AND 3", name="choice_valid"),
        CheckConstraint("elapsed_ms >= 0", name="elapsed_not_negative"),
        UniqueConstraint("round_id", "user_id", "position"),
    )

    round_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rounds.id", ondelete="RESTRICT"))
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int] = mapped_column(SmallInteger)
    choice: Mapped[int] = mapped_column(SmallInteger)
    is_correct: Mapped[bool]
    elapsed_ms: Mapped[int]
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Result(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "results"
    __table_args__ = (
        UniqueConstraint("round_id", "user_id"),
        UniqueConstraint("round_id", "rank"),
    )

    round_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("rounds.id", ondelete="RESTRICT"))
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    correct_count: Mapped[int] = mapped_column(SmallInteger)
    score: Mapped[int]
    total_time_ms: Mapped[int]
    rank: Mapped[int] = mapped_column(SmallInteger)
    is_winner: Mapped[bool]
    entry_id: Mapped[uuid.UUID | None]
    wrong_count: Mapped[int | None] = mapped_column(SmallInteger)
    draw_number: Mapped[str | None] = mapped_column(String(64))
    decided_by_draw: Mapped[bool] = mapped_column(server_default=false())
