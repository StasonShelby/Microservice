from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, UserRecord
from app.schemas import (
    AcademicStatus,
    UpdateUserStatusRequest,
    UserAccessContext,
    UserCategory,
    UserPageResponse,
    UserProfile,
)
from shared.auth import AuthUser, require_roles
from shared.context import CorrelationIdMiddleware, configure_logging, get_correlation_id
from shared.events import KafkaEventBus
from shared.idempotency import (
    IdempotencyBase,
    lookup_idempotency,
    parse_idempotency_key,
    store_idempotency,
)
from shared.pagination import build_page_meta
from shared.problem import ProblemException, register_problem_handlers

SERVICE_NAME = os.getenv("SERVICE_NAME", "identity-directory-service")
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://edu_user:edu_pass@postgres:5432/identity_db"
)

logger = configure_logging(SERVICE_NAME)
engine = create_async_engine(DATABASE_URL, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
event_bus = KafkaEventBus(SERVICE_NAME)


def _to_profile(u: UserRecord) -> UserProfile:
    return UserProfile(
        userId=UUID(str(u.user_id)),
        fullName=u.full_name,
        email=u.email,
        category=UserCategory(u.category),
        status=AcademicStatus(u.status),
        orgUnitId=UUID(str(u.org_unit_id)),
        orgUnitName=u.org_unit_name,
        groupCodes=list(u.group_codes or []),
    )


async def get_db():
    async with SessionLocal() as session:
        yield session


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(IdempotencyBase.metadata.create_all)
    await event_bus.start()
    yield
    await event_bus.stop()
    await engine.dispose()


app = FastAPI(
    title="identity-directory-service",
    version="1.0.0",
    description="Микросервис реестра учётных записей и оргструктуры вуза (Source of Truth).",
    lifespan=lifespan,
)
app.add_middleware(CorrelationIdMiddleware)
register_problem_handlers(app)


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/api/v1/users", response_model=UserPageResponse, tags=["public"])
async def list_users(
    page: int = Query(default=0, ge=0),
    size: int = Query(default=20, ge=1, le=100),
    status: Optional[AcademicStatus] = Query(default=None),
    orgUnitId: Optional[UUID] = Query(default=None),
    search: Optional[str] = Query(default=None),
    _user: AuthUser = Depends(require_roles("DEAN_STAFF", "METHODIST", "TEACHER", "SYSTEM_ADMIN")),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(UserRecord)
    count_stmt = select(func.count()).select_from(UserRecord)

    if status is not None:
        stmt = stmt.where(UserRecord.status == status.value)
        count_stmt = count_stmt.where(UserRecord.status == status.value)
    if orgUnitId is not None:
        stmt = stmt.where(UserRecord.org_unit_id == str(orgUnitId))
        count_stmt = count_stmt.where(UserRecord.org_unit_id == str(orgUnitId))
    if search:
        pattern = f"%{search.strip()}%"
        cond = or_(UserRecord.full_name.ilike(pattern), UserRecord.email.ilike(pattern))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = (
        await db.execute(
            stmt.order_by(UserRecord.full_name).offset(page * size).limit(size)
        )
    ).scalars().all()

    return UserPageResponse(
        items=[_to_profile(r) for r in rows],
        meta=build_page_meta(page, size, total),
    )


@app.get("/api/v1/users/{userId}", response_model=UserProfile, tags=["public"])
async def get_user_by_id(
    userId: UUID,
    current_user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role == "STUDENT" and current_user.sub != str(userId):
        raise ProblemException(403, "Студент может просматривать только собственный профиль")
    user = await db.get(UserRecord, str(userId))
    if user is None:
        raise ProblemException(404, f"Пользователь {userId} не найден")
    return _to_profile(user)


@app.patch("/api/v1/users/{userId}/status", response_model=UserProfile, tags=["public"])
async def update_user_status(
    userId: UUID,
    body: UpdateUserStatusRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _user: AuthUser = Depends(require_roles("DEAN_STAFF", "SYSTEM_ADMIN")),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = f"PATCH /api/v1/users/{userId}/status"
    payload_dict = body.model_dump(mode="json")

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    user = await db.get(UserRecord, str(userId))
    if user is None:
        raise ProblemException(404, f"Пользователь {userId} не найден")

    previous_status = user.status
    if previous_status == AcademicStatus.EXPELLED.value and body.status != AcademicStatus.ACTIVE:
        raise ProblemException(
            409,
            "Недопустимый переход статуса: пользователь уже находится в статусе EXPELLED",
        )

    now = datetime.now(timezone.utc)
    user.status = body.status.value
    user.last_order_number = body.orderNumber
    user.last_status_reason = body.reason
    user.updated_at = now

    profile_json = _to_profile(user).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 200, profile_json)
    await db.commit()

    if body.status == AcademicStatus.EXPELLED and previous_status != AcademicStatus.EXPELLED.value:
        await event_bus.publish(
            topic="identity.events",
            key=str(userId),
            event_type="user.expelled",
            payload={
                "userId": str(userId),
                "previousStatus": previous_status,
                "newStatus": AcademicStatus.EXPELLED.value,
                "orderNumber": body.orderNumber,
                "effectiveAt": now.isoformat().replace("+00:00", "Z"),
            },
            correlation_id=get_correlation_id(),
        )
        logger.info("Пользователь %s отчислен по приказу %s; событие user.expelled отправлено", userId, body.orderNumber)

    return JSONResponse(status_code=200, content=profile_json)


@app.get("/internal/v1/users/{userId}/context", response_model=UserAccessContext, tags=["internal"])
async def get_internal_user_context(
    userId: UUID,
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(UserRecord, str(userId))
    if user is None:
        raise ProblemException(404, f"Пользователь {userId} не найден")
    return UserAccessContext(
        userId=UUID(str(user.user_id)),
        status=AcademicStatus(user.status),
        category=UserCategory(user.category),
        orgUnitId=UUID(str(user.org_unit_id)),
        departmentCode=user.department_code,
        courseYear=user.course_year,
        groupIds=[UUID(str(gid)) for gid in (user.group_ids or [])],
        groupCodes=list(user.group_codes or []),
    )
