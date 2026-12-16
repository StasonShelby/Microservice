from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db_types import JSONType, UUIDStr


class Base(DeclarativeBase):
    pass


class UserRecord(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(UUIDStr, primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    org_unit_id: Mapped[str] = mapped_column(UUIDStr, nullable=False)
    org_unit_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    department_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    course_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    group_ids: Mapped[Any] = mapped_column(JSONType, nullable=False, default=list)
    group_codes: Mapped[Any] = mapped_column(JSONType, nullable=False, default=list)
    last_order_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_status_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
