from __future__ import annotations

from typing import Optional
from uuid import UUID
from pydantic import BaseModel, Field

from shared.pagination import PageMeta


class Role(BaseModel):
    roleId: UUID
    code: str
    name: str
    requiresApproval: bool
    maxDurationDays: Optional[int] = Field(default=None, ge=1)
    permissions: list[str]
    incompatibleRoleCodes: list[str] = Field(default_factory=list)
    active: bool


class RolePageResponse(BaseModel):
    items: list[Role]
    meta: PageMeta


class CreateRoleRequest(BaseModel):
    code: str = Field(..., pattern=r"^[A-Z0-9_]{3,64}$")
    name: str = Field(..., min_length=3, max_length=150)
    requiresApproval: bool
    maxDurationDays: Optional[int] = Field(default=None, ge=1, le=1825)
    permissions: list[str] = Field(..., min_length=1)
    incompatibleRoleCodes: list[str] = Field(default_factory=list)


class UpdateRolePermissionsRequest(BaseModel):
    permissions: list[str] = Field(..., min_length=1)


class RoleValidationResult(BaseModel):
    roleId: UUID
    roleCode: str
    valid: bool
    requiresApproval: bool
    approverRole: Optional[str] = None
    maxDurationDays: Optional[int] = None
    incompatibleRoleCodes: list[str] = Field(default_factory=list)


class AutoPolicyEvalRequest(BaseModel):
    userId: UUID
    category: str
    orgUnitId: UUID
    courseYear: Optional[int] = None
    groupCodes: list[str] = Field(default_factory=list)


class AutoRoleAssignment(BaseModel):
    roleId: UUID
    roleCode: str
    resourceScope: str
    ttlDays: int


class AutoPolicyEvalResponse(BaseModel):
    assignments: list[AutoRoleAssignment]
