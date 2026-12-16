from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID
from pydantic import BaseModel, Field

from shared.pagination import PageMeta


class RequestStatus(str, Enum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    PROVISIONING = "PROVISIONING"
    PROVISIONING_RETRY_PENDING = "PROVISIONING_RETRY_PENDING"
    APPROVED_AND_ACTIVE = "APPROVED_AND_ACTIVE"
    REJECTED = "REJECTED"
    PROVISIONING_FAILED = "PROVISIONING_FAILED"
    CANCELLED_USER_EXPELLED = "CANCELLED_USER_EXPELLED"


class CreateAccessRequest(BaseModel):
    targetUserId: UUID
    roleId: UUID
    resourceScope: str = Field(..., min_length=2, max_length=255)
    durationDays: int = Field(..., ge=1, le=365)
    justification: str = Field(..., min_length=10, max_length=1000)


class ApprovalDecisionRequest(BaseModel):
    comment: Optional[str] = Field(default=None, max_length=500)


class AccessRequest(BaseModel):
    requestId: UUID
    targetUserId: UUID
    roleId: UUID
    resourceScope: str
    durationDays: int
    status: RequestStatus
    failureReason: Optional[str] = None
    createdAt: datetime


class AccessRequestPageResponse(BaseModel):
    items: list[AccessRequest]
    meta: PageMeta
