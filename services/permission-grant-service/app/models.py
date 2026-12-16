from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from sqlalchemy import DateTime, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db_types import JSONType, UUIDStr


class Base(DeclarativeBase):
    pass


class UserRoleGrantRecord(Base):
    __tablename__ = "user_role_grants"

    grant_id: Mapped[str] = mapped_column(UUIDStr, primary_key=True)
    source_request_id: Mapped[Optional[str]] = mapped_column(UUIDStr, nullable=True)
    user_id: Mapped[str] = mapped_column(UUIDStr, nullable=False, index=True)
    role_id: Mapped[str] = mapped_column(UUIDStr, nullable=False)
    role_code: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_scope: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RolePermissionsProjection(Base):
    __tablename__ = "role_permissions_projection"

    role_id: Mapped[str] = mapped_column(UUIDStr, primary_key=True)
    role_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    permissions: Mapped[Any] = mapped_column(JSONType, nullable=False, default=list)
    incompatible_role_codes: Mapped[Any] = mapped_column(JSONType, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


class ProcessedEventRecord(Base):
    __tablename__ = "processed_events"

    event_id: Mapped[str] = mapped_column(UUIDStr, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
