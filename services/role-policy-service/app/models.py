from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db_types import JSONType, UUIDStr


class Base(DeclarativeBase):
    pass


class RoleRecord(Base):
    __tablename__ = "roles"

    role_id: Mapped[str] = mapped_column(UUIDStr, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    approver_role: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    max_duration_days: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    permissions: Mapped[Any] = mapped_column(JSONType, nullable=False, default=list)
    incompatible_role_codes: Mapped[Any] = mapped_column(JSONType, nullable=False, default=list)
    allowed_categories: Mapped[Any] = mapped_column(
        JSONType,
        nullable=False,
        default=lambda: ["STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN"],
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
