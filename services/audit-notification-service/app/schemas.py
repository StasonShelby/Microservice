from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Optional
from uuid import UUID
from pydantic import BaseModel

from shared.pagination import PageMeta


class AuditLogEntry(BaseModel):
    auditId: UUID
    eventId: UUID
    correlationId: UUID
    eventType: str
    producer: str
    targetUserId: Optional[UUID] = None
    occurredAt: datetime
    details: dict[str, Any]


class AuditLogPageResponse(BaseModel):
    items: list[AuditLogEntry]
    meta: PageMeta


class NotificationChannel(str, Enum):
    EMAIL = "EMAIL"
    PORTAL_PUSH = "PORTAL_PUSH"


class DeliveryStatus(str, Enum):
    SENT = "SENT"
    FAILED = "FAILED"
    RETRYING = "RETRYING"


class NotificationEntry(BaseModel):
    notificationId: UUID
    recipientUserId: UUID
    channel: NotificationChannel
    subject: str
    deliveryStatus: DeliveryStatus
    sentAt: datetime


class NotificationPageResponse(BaseModel):
    items: list[NotificationEntry]
    meta: PageMeta
