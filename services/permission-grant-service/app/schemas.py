from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID
from pydantic import BaseModel, Field

from shared.pagination import PageMeta


class GrantStatus(str, Enum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class UserRoleGrant(BaseModel):
    grantId: UUID
    sourceRequestId: Optional[UUID] = None
    userId: UUID
    roleId: UUID
    roleCode: str
    resourceScope: str
    status: GrantStatus
    grantedAt: datetime
    expiresAt: datetime


class GrantPageResponse(BaseModel):
    items: list[UserRoleGrant]
    meta: PageMeta


class AccessCheckRequest(BaseModel):
    userId: UUID
    resourceScope: str
    permission: str


class AccessCheckResponse(BaseModel):
    allowed: bool
    matchedGrantId: Optional[UUID] = None
    evaluatedFromCache: bool


class ProvisionGrantRequest(BaseModel):
    sourceRequestId: UUID
    userId: UUID
    roleId: UUID
    roleCode: str
    resourceScope: str
    durationDays: int = Field(..., ge=1)
    incompatibleRoleCodes: list[str] = Field(default_factory=list)
