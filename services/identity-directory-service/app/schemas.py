from __future__ import annotations

from enum import Enum
from typing import Optional
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field

from shared.pagination import PageMeta


class AcademicStatus(str, Enum):
    ACTIVE = "ACTIVE"
    ACADEMIC_LEAVE = "ACADEMIC_LEAVE"
    SUSPENDED = "SUSPENDED"
    EXPELLED = "EXPELLED"


class UserCategory(str, Enum):
    STUDENT = "STUDENT"
    TEACHER = "TEACHER"
    METHODIST = "METHODIST"
    DEAN_STAFF = "DEAN_STAFF"
    SYSTEM_ADMIN = "SYSTEM_ADMIN"


class UserProfile(BaseModel):
    userId: UUID
    fullName: str
    email: EmailStr
    category: UserCategory
    status: AcademicStatus
    orgUnitId: UUID
    orgUnitName: Optional[str] = None
    groupCodes: list[str] = Field(default_factory=list)


class UserPageResponse(BaseModel):
    items: list[UserProfile]
    meta: PageMeta


class UpdateUserStatusRequest(BaseModel):
    status: AcademicStatus
    orderNumber: str = Field(..., min_length=2, max_length=64)
    reason: Optional[str] = Field(default=None, max_length=500)


class UserAccessContext(BaseModel):
    userId: UUID
    status: AcademicStatus
    category: UserCategory
    orgUnitId: UUID
    departmentCode: Optional[str] = None
    courseYear: Optional[int] = Field(default=None, ge=1, le=6)
    groupIds: list[UUID] = Field(default_factory=list)
    groupCodes: list[str] = Field(default_factory=list)
