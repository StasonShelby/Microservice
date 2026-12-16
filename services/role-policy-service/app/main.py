from __future__ import annotations

import json
import os
import uuid
from contextlib import asynccontextmanager
from typing import Optional
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base, RoleRecord
from app.schemas import (
    AutoPolicyEvalRequest,
    AutoPolicyEvalResponse,
    AutoRoleAssignment,
    CreateRoleRequest,
    Role,
    RolePageResponse,
    RoleValidationResult,
    UpdateRolePermissionsRequest,
)
from shared.auth import AuthUser, require_roles
from shared.context import CorrelationIdMiddleware, configure_logging, get_correlation_id
from shared.domain_rules import evaluate_abac_rules
from shared.events import KafkaEventBus
from shared.idempotency import (
    IdempotencyBase,
    lookup_idempotency,
    parse_idempotency_key,
    store_idempotency,
)
from shared.pagination import build_page_meta
from shared.problem import ProblemException, register_problem_handlers

SERVICE_NAME = os.getenv("SERVICE_NAME", "role-policy-service")
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://edu_user:edu_pass@postgres:5432/policy_db"
)
REDIS_URL = os.getenv("REDIS_URL", "")

logger = configure_logging(SERVICE_NAME)
engine = create_async_engine(DATABASE_URL, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
event_bus = KafkaEventBus(SERVICE_NAME)
redis_client = None


def _to_role(r: RoleRecord) -> Role:
    return Role(
        roleId=UUID(str(r.role_id)),
        code=r.code,
        name=r.name,
        requiresApproval=bool(r.requires_approval),
        maxDurationDays=r.max_duration_days,
        permissions=list(r.permissions or []),
        incompatibleRoleCodes=list(r.incompatible_role_codes or []),
        active=bool(r.active),
    )


async def _cache_get(key: str) -> Optional[dict]:
    if redis_client is None:
        return None
    try:
        raw = await redis_client.get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None


async def _cache_set(key: str, value: dict, ttl: int = 300) -> None:
    if redis_client is None:
        return
    try:
        await redis_client.set(key, json.dumps(value, ensure_ascii=False), ex=ttl)
    except Exception:
        pass


async def _cache_delete_prefix(prefix: str) -> None:
    if redis_client is None:
        return
    try:
        async for key in redis_client.scan_iter(match=f"{prefix}*"):
            await redis_client.delete(key)
    except Exception:
        pass


async def get_db():
    async with SessionLocal() as session:
        yield session


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global redis_client
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(IdempotencyBase.metadata.create_all)
    if REDIS_URL:
        import redis.asyncio as aioredis
        redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    await event_bus.start()
    yield
    await event_bus.stop()
    if redis_client is not None:
        await redis_client.aclose()
    await engine.dispose()


app = FastAPI(
    title="role-policy-service",
    version="1.0.0",
    description="Микросервис ролевой модели (RBAC), правил ABAC и матрицы конфликтов SoD.",
    lifespan=lifespan,
)
app.add_middleware(CorrelationIdMiddleware)
register_problem_handlers(app)


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/api/v1/roles", response_model=RolePageResponse, tags=["public"])
async def list_roles(
    page: int = Query(default=0, ge=0),
    size: int = Query(default=20, ge=1, le=100),
    activeOnly: bool = Query(default=True),
    _user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(RoleRecord)
    count_stmt = select(func.count()).select_from(RoleRecord)
    if activeOnly:
        stmt = stmt.where(RoleRecord.active.is_(True))
        count_stmt = count_stmt.where(RoleRecord.active.is_(True))

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = (
        await db.execute(stmt.order_by(RoleRecord.code).offset(page * size).limit(size))
    ).scalars().all()
    return RolePageResponse(
        items=[_to_role(r) for r in rows],
        meta=build_page_meta(page, size, total),
    )


@app.post("/api/v1/roles", response_model=Role, status_code=201, tags=["public"])
async def create_role(
    body: CreateRoleRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _user: AuthUser = Depends(require_roles("SYSTEM_ADMIN")),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = "POST /api/v1/roles"
    payload_dict = body.model_dump(mode="json")

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    existing = (
        await db.execute(select(RoleRecord).where(RoleRecord.code == body.code))
    ).scalar_one_or_none()
    if existing is not None:
        raise ProblemException(409, f"Роль с кодом {body.code} уже существует")

    rec = RoleRecord(
        role_id=str(uuid.uuid4()),
        code=body.code,
        name=body.name,
        requires_approval=body.requiresApproval,
        approver_role="DEAN_STAFF" if body.requiresApproval else None,
        max_duration_days=body.maxDurationDays,
        permissions=body.permissions,
        incompatible_role_codes=body.incompatibleRoleCodes,
        active=True,
    )
    db.add(rec)
    role_json = _to_role(rec).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 201, role_json)
    await db.commit()

    await event_bus.publish(
        topic="policy.events",
        key=str(rec.role_id),
        event_type="role.permissions.updated",
        payload={
            "roleId": str(rec.role_id),
            "roleCode": rec.code,
            "updatedPermissions": list(rec.permissions),
        },
        correlation_id=get_correlation_id(),
    )
    return JSONResponse(status_code=201, content=role_json)


@app.patch("/api/v1/roles/{roleId}/permissions", response_model=Role, tags=["public"])
async def update_role_permissions(
    roleId: UUID,
    body: UpdateRolePermissionsRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _user: AuthUser = Depends(require_roles("SYSTEM_ADMIN")),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = f"PATCH /api/v1/roles/{roleId}/permissions"
    payload_dict = body.model_dump(mode="json")

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    rec = await db.get(RoleRecord, str(roleId))
    if rec is None:
        raise ProblemException(404, f"Роль {roleId} не найдена")

    rec.permissions = body.permissions
    role_json = _to_role(rec).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 200, role_json)
    await db.commit()
    await _cache_delete_prefix(f"role_val:{roleId}:")

    await event_bus.publish(
        topic="policy.events",
        key=str(roleId),
        event_type="role.permissions.updated",
        payload={
            "roleId": str(roleId),
            "roleCode": rec.code,
            "updatedPermissions": list(rec.permissions),
        },
        correlation_id=get_correlation_id(),
    )
    return JSONResponse(status_code=200, content=role_json)


@app.get(
    "/internal/v1/roles/{roleId}/validation",
    response_model=RoleValidationResult,
    tags=["internal"],
)
async def validate_role_for_grant(
    roleId: UUID,
    userCategory: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    cache_key = f"role_val:{roleId}:{userCategory}"
    cached = await _cache_get(cache_key)
    if cached is not None:
        return RoleValidationResult(**cached)

    rec = await db.get(RoleRecord, str(roleId))
    if rec is None:
        raise ProblemException(404, f"Роль {roleId} не найдена")
    if not rec.active:
        raise ProblemException(422, f"Роль {rec.code} деактивирована и не может быть выдана")

    allowed_categories = set(rec.allowed_categories or [])
    is_valid = not allowed_categories or userCategory in allowed_categories

    result = RoleValidationResult(
        roleId=UUID(str(rec.role_id)),
        roleCode=rec.code,
        valid=is_valid,
        requiresApproval=bool(rec.requires_approval),
        approverRole=rec.approver_role,
        maxDurationDays=rec.max_duration_days,
        incompatibleRoleCodes=list(rec.incompatible_role_codes or []),
    )
    await _cache_set(cache_key, result.model_dump(mode="json"))
    return result


@app.post(
    "/internal/v1/policies/evaluate-auto",
    response_model=AutoPolicyEvalResponse,
    tags=["internal"],
)
async def evaluate_auto_policies(
    body: AutoPolicyEvalRequest,
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(select(RoleRecord).where(RoleRecord.active.is_(True)))
    ).scalars().all()
    catalog = {r.code: str(r.role_id) for r in rows}
    raw_assignments = evaluate_abac_rules(
        category=body.category,
        org_unit_id=str(body.orgUnitId),
        course_year=body.courseYear,
        group_codes=body.groupCodes,
        role_catalog=catalog,
    )
    return AutoPolicyEvalResponse(
        assignments=[AutoRoleAssignment(**item) for item in raw_assignments]
    )
