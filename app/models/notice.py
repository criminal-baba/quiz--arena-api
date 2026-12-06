import uuid
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin

AnnouncementState = Literal["upcoming", "active", "ended"]


class Announcement(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "announcements"
    __table_args__ = (CheckConstraint("ends_at > starts_at", name="ends_after_start"),)

    title_en: Mapped[str] = mapped_column(String(120))
    title_bn: Mapped[str] = mapped_column(String(120))
    body_en: Mapped[str] = mapped_column(String(1000))
    body_bn: Mapped[str] = mapped_column(String(1000))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @property
    def state(self) -> AnnouncementState:
        now = datetime.now(UTC)
        if self.starts_at > now:
            return "upcoming"
        return "active" if self.ends_at > now else "ended"
