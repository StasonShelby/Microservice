from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Header, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import (
    Base,
    ProcessedEventRecord,
    RolePermissionsProjection,
    UserRoleGrantRecord,
)
from app.schemas import (
    AccessCheckRequest,
    AccessCheckResponse,
    GrantPageResponse,
    GrantStatus,
    ProvisionGrantRequest,
    UserRoleGrant,
)
from shared.auth import AuthUser, require_roles
from shared.context import CorrelationIdMiddleware, configure_logging, get_correlation_id
from shared.domain_rules import check_sod_conflict, scopes_overlap
from shared.events import KafkaEventBus
from shared.idempotency import (
    IdempotencyBase,
    lookup_idempotency,
    parse_idempotency_key,
    store_idempotency,
)
from shared.pagination import build_page_meta
from shared.problem import ProblemException, register_problem_handlers

SERVICE_NAME = os.getenv("SERVICE_NAME", "permission-grant-service")
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://edu_user:edu_pass@postgres:5432/grants_db"
)
REDIS_URL = os.getenv("REDIS_URL", "")
KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")
ROLE_POLICY_URL = os.getenv("ROLE_POLICY_URL", "http://role-policy-service:8080")
IDENTITY_DIRECTORY_URL = os.getenv(
    "IDENTITY_DIRECTORY_URL", "http://identity-directory-service:8080"
)

logger = configure_logging(SERVICE_NAME)
engine = create_async_engine(DATABASE_URL, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
event_bus = KafkaEventBus(SERVICE_NAME)
redis_client = None
consumer_task: Optional[asyncio.Task] = None


def _to_grant(g: UserRoleGrantRecord) -> UserRoleGrant:
    return UserRoleGrant(
        grantId=UUID(str(g.grant_id)),
        sourceRequestId=UUID(str(g.source_request_id)) if g.source_request_id else None,
        userId=UUID(str(g.user_id)),
        roleId=UUID(str(g.role_id)),
        roleCode=g.role_code,
        resourceScope=g.resource_scope,
        status=GrantStatus(g.status),
        grantedAt=g.granted_at,
        expiresAt=g.expires_at,
    )


def _pdp_cache_key(user_id: str, scope: str, permission: str) -> str:
    return f"pdp:{user_id}:{scope}:{permission}"


async def _invalidate_user_cache(user_id: str) -> None:
    if redis_client is None:
        return
    try:
        async for key in redis_client.scan_iter(match=f"pdp:{user_id}:*"):
            await redis_client.delete(key)
    except Exception as exc:
        logger.warning("Ошибка очистки Redis-кэша для пользователя %s: %s", user_id, exc)


async def _invalidate_all_pdp_cache() -> None:
    if redis_client is None:
        return
    try:
        async for key in redis_client.scan_iter(match="pdp:*"):
            await redis_client.delete(key)
    except Exception as exc:
        logger.warning("Ошибка полной очистки Redis PDP-кэша: %s", exc)


async def _warm_grant_cache(
    db: AsyncSession, user_id: str, role_id: str, scope: str, grant_id: str, ttl_sec: int
) -> None:
    if redis_client is None:
        return
    proj = await db.get(RolePermissionsProjection, role_id)
    perms = list(proj.permissions) if proj else []
    payload = json.dumps({"allowed": True, "matchedGrantId": grant_id})
    try:
        for perm in perms:
            await redis_client.set(_pdp_cache_key(user_id, scope, perm), payload, ex=min(ttl_sec, 3600))
    except Exception as exc:
        logger.warning("Ошибка прогрева Redis-кэша: %s", exc)


async def _handle_kafka_event(envelope: dict) -> None:
    event_id = envelope.get("eventId")
    event_type = envelope.get("eventType")
    correlation_id = envelope.get("correlationId")
    payload = envelope.get("payload") or {}
    if not event_id or not event_type:
        return

    async with SessionLocal() as db:
        already = await db.get(ProcessedEventRecord, str(event_id))
        if already is not None:
            return

        if event_type == "user.expelled":
            user_id = str(payload.get("userId", ""))
            if user_id:
                active_grants = (
                    await db.execute(
                        select(UserRoleGrantRecord).where(
                            UserRoleGrantRecord.user_id == user_id,
                            UserRoleGrantRecord.status == GrantStatus.ACTIVE.value,
                        )
                    )
                ).scalars().all()
                revoked_ids = []
                for g in active_grants:
                    g.status = GrantStatus.REVOKED.value
                    revoked_ids.append(str(g.grant_id))
                db.add(ProcessedEventRecord(event_id=str(event_id), event_type=event_type))
                await db.commit()
                await _invalidate_user_cache(user_id)
                for gid in revoked_ids:
                    await event_bus.publish(
                        topic="grants.events",
                        key=user_id,
                        event_type="grant.revoked",
                        payload={
                            "grantId": gid,
                            "userId": user_id,
                            "reason": f"USER_EXPELLED ({payload.get('orderNumber', '')})",
                        },
                        correlation_id=correlation_id,
                    )
                logger.info(
                    "Каскадный отзыв по user.expelled: user=%s, отозвано грантов=%d",
                    user_id,
                    len(revoked_ids),
                )
        elif event_type == "role.permissions.updated":
            role_id = str(payload.get("roleId", ""))
            role_code = str(payload.get("roleCode", ""))
            updated_perms = list(payload.get("updatedPermissions") or [])
            if role_id:
                proj = await db.get(RolePermissionsProjection, role_id)
                if proj is None:
                    db.add(
                        RolePermissionsProjection(
                            role_id=role_id,
                            role_code=role_code,
                            permissions=updated_perms,
                            incompatible_role_codes=[],
                        )
                    )
                else:
                    proj.permissions = updated_perms
                    proj.updated_at = datetime.now(timezone.utc)
                db.add(ProcessedEventRecord(event_id=str(event_id), event_type=event_type))
                await db.commit()
                await _invalidate_all_pdp_cache()
                logger.info("Обновлена проекция прав роли %s, Redis PDP-кэш инвалидирован", role_code)
        else:
            db.add(ProcessedEventRecord(event_id=str(event_id), event_type=event_type))
            await db.commit()


async def _kafka_consumer_loop() -> None:
    if not KAFKA_BOOTSTRAP_SERVERS or KAFKA_BOOTSTRAP_SERVERS == "memory":
        return
    from aiokafka import AIOKafkaConsumer

    while True:
        consumer = None
        try:
            consumer = AIOKafkaConsumer(
                "identity.events",
                "policy.events",
                bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
                group_id="permission-grant-service-group",
                auto_offset_reset="earliest",
                value_deserializer=lambda m: json.loads(m.decode("utf-8")),
            )
            await consumer.start()
            logger.info("Kafka Consumer permission-grant-service запущен (identity.events, policy.events)")
            async for msg in consumer:
                try:
                    await _handle_kafka_event(msg.value)
                except Exception as exc:
                    logger.error("Ошибка обработки события Kafka: %s", exc)
        except asyncio.CancelledError:
            if consumer is not None:
                await consumer.stop()
            raise
        except Exception as exc:
            logger.warning("Переподключение Kafka Consumer permission-grant-service: %s", exc)
            if consumer is not None:
                await consumer.stop()
            await asyncio.sleep(3)


async def get_db():
    async with SessionLocal() as session:
        yield session


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global redis_client, consumer_task
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(IdempotencyBase.metadata.create_all)
    if REDIS_URL:
        import redis.asyncio as aioredis
        redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    await event_bus.start()
    consumer_task = asyncio.create_task(_kafka_consumer_loop())
    yield
    if consumer_task is not None:
        consumer_task.cancel()
        try:
            await consumer_task
        except asyncio.CancelledError:
            pass
    await event_bus.stop()
    if redis_client is not None:
        await redis_client.aclose()
    await engine.dispose()


app = FastAPI(
    title="permission-grant-service",
    version="1.0.0",
    description="Микросервис действующих грантов, проверки SoD и PDP с кэшем Redis.",
    lifespan=lifespan,
)
app.add_middleware(CorrelationIdMiddleware)
register_problem_handlers(app)


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/api/v1/users/{userId}/grants", response_model=GrantPageResponse, tags=["public"])
async def list_user_grants(
    userId: UUID,
    page: int = Query(default=0, ge=0),
    size: int = Query(default=20, ge=1, le=100),
    activeOnly: bool = Query(default=True),
    current_user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
    db: AsyncSession = Depends(get_db),
):
    if current_user.role == "STUDENT" and current_user.sub != str(userId):
        raise ProblemException(403, "Студент может просматривать только собственные гранты")

    stmt = select(UserRoleGrantRecord).where(UserRoleGrantRecord.user_id == str(userId))
    count_stmt = (
        select(func.count())
        .select_from(UserRoleGrantRecord)
        .where(UserRoleGrantRecord.user_id == str(userId))
    )
    if activeOnly:
        stmt = stmt.where(UserRoleGrantRecord.status == GrantStatus.ACTIVE.value)
        count_stmt = count_stmt.where(UserRoleGrantRecord.status == GrantStatus.ACTIVE.value)

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = (
        await db.execute(
            stmt.order_by(UserRoleGrantRecord.granted_at.desc()).offset(page * size).limit(size)
        )
    ).scalars().all()

    return GrantPageResponse(
        items=[_to_grant(r) for r in rows],
        meta=build_page_meta(page, size, total),
    )


@app.post("/api/v1/access-check", response_model=AccessCheckResponse, tags=["public"])
async def check_user_access(
    body: AccessCheckRequest,
    _user: AuthUser = Depends(
        require_roles("LMS_SERVICE", "DEAN_STAFF", "SYSTEM_ADMIN", "TEACHER", "STUDENT")
    ),
    db: AsyncSession = Depends(get_db),
):
    cache_key = _pdp_cache_key(str(body.userId), body.resourceScope, body.permission)
    if redis_client is not None:
        try:
            raw = await redis_client.get(cache_key)
            if raw is not None:
                data = json.loads(raw)
                return AccessCheckResponse(
                    allowed=bool(data["allowed"]),
                    matchedGrantId=UUID(data["matchedGrantId"]) if data.get("matchedGrantId") else None,
                    evaluatedFromCache=True,
                )
        except Exception as exc:
            logger.warning("Ошибка чтения Redis-кэша PDP: %s", exc)

    now = datetime.now(timezone.utc)
    active_grants = (
        await db.execute(
            select(UserRoleGrantRecord).where(
                UserRoleGrantRecord.user_id == str(body.userId),
                UserRoleGrantRecord.status == GrantStatus.ACTIVE.value,
            )
        )
    ).scalars().all()

    projections = {
        str(p.role_id): list(p.permissions or [])
        for p in (await db.execute(select(RolePermissionsProjection))).scalars().all()
    }

    matched_id: Optional[str] = None
    for g in active_grants:
        exp = g.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= now:
            continue
        if not scopes_overlap(body.resourceScope, g.resource_scope):
            continue
        perms = projections.get(str(g.role_id), [])
        if body.permission in perms:
            matched_id = str(g.grant_id)
            break

    allowed = matched_id is not None
    if redis_client is not None:
        try:
            await redis_client.set(
                cache_key,
                json.dumps({"allowed": allowed, "matchedGrantId": matched_id}),
                ex=300,
            )
        except Exception:
            pass

    return AccessCheckResponse(
        allowed=allowed,
        matchedGrantId=UUID(matched_id) if matched_id else None,
        evaluatedFromCache=False,
    )


@app.post("/internal/v1/grants", response_model=UserRoleGrant, status_code=201, tags=["internal"])
async def provision_grant(
    body: ProvisionGrantRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = "POST /internal/v1/grants"
    payload_dict = body.model_dump(mode="json")

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    active_grants = (
        await db.execute(
            select(UserRoleGrantRecord).where(
                UserRoleGrantRecord.user_id == str(body.userId),
                UserRoleGrantRecord.status == GrantStatus.ACTIVE.value,
            )
        )
    ).scalars().all()

    proj_map = {
        str(p.role_id): list(p.incompatible_role_codes or [])
        for p in (await db.execute(select(RolePermissionsProjection))).scalars().all()
    }

    grant_dicts = [
        {
            "status": g.status,
            "roleCode": g.role_code,
            "resourceScope": g.resource_scope,
            "incompatibleRoleCodes": proj_map.get(str(g.role_id), []),
        }
        for g in active_grants
    ]

    for g in active_grants:
        if g.role_code == body.roleCode and g.resource_scope == body.resourceScope:
            raise ProblemException(
                409,
                f"У пользователя уже имеется активный грант роли {body.roleCode} на ресурс {body.resourceScope}",
            )

    sod_error = check_sod_conflict(
        new_role_code=body.roleCode,
        new_resource_scope=body.resourceScope,
        new_incompatible_role_codes=body.incompatibleRoleCodes,
        active_grants=grant_dicts,
    )
    if sod_error is not None:
        await event_bus.publish(
            topic="grants.events",
            key=str(body.userId),
            event_type="grant.provisioning.failed",
            payload={
                "sourceRequestId": str(body.sourceRequestId),
                "userId": str(body.userId),
                "roleId": str(body.roleId),
                "roleCode": body.roleCode,
                "resourceScope": body.resourceScope,
                "reason": "SOD_CONFLICT",
                "detail": sod_error,
            },
            correlation_id=get_correlation_id(),
        )
        raise ProblemException(409, sod_error)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=body.durationDays)
    grant_rec = UserRoleGrantRecord(
        grant_id=str(uuid.uuid4()),
        source_request_id=str(body.sourceRequestId),
        user_id=str(body.userId),
        role_id=str(body.roleId),
        role_code=body.roleCode,
        resource_scope=body.resourceScope,
        status=GrantStatus.ACTIVE.value,
        granted_at=now,
        expires_at=expires_at,
    )
    db.add(grant_rec)

    grant_json = _to_grant(grant_rec).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 201, grant_json)
    await db.commit()

    await _warm_grant_cache(
        db=db,
        user_id=str(body.userId),
        role_id=str(body.roleId),
        scope=body.resourceScope,
        grant_id=str(grant_rec.grant_id),
        ttl_sec=body.durationDays * 86400,
    )

    await event_bus.publish(
        topic="grants.events",
        key=str(body.userId),
        event_type="grant.provisioned",
        payload={
            "grantId": str(grant_rec.grant_id),
            "sourceRequestId": str(body.sourceRequestId),
            "userId": str(body.userId),
            "roleId": str(body.roleId),
            "resourceScope": body.resourceScope,
            "expiresAt": expires_at.isoformat().replace("+00:00", "Z"),
        },
        correlation_id=get_correlation_id(),
    )

    return JSONResponse(status_code=201, content=grant_json)


@app.delete("/internal/v1/grants/{grantId}", status_code=204, tags=["internal"])
async def revoke_grant(
    grantId: UUID,
    db: AsyncSession = Depends(get_db),
):
    grant = await db.get(UserRoleGrantRecord, str(grantId))
    if grant is None:
        raise ProblemException(404, f"Грант {grantId} не найден")
    if grant.status != GrantStatus.ACTIVE.value:
        raise ProblemException(409, f"Грант {grantId} уже находится в статусе {grant.status}")

    grant.status = GrantStatus.REVOKED.value
    await db.commit()
    await _invalidate_user_cache(str(grant.user_id))

    await event_bus.publish(
        topic="grants.events",
        key=str(grant.user_id),
        event_type="grant.revoked",
        payload={
            "grantId": str(grantId),
            "userId": str(grant.user_id),
            "roleId": str(grant.role_id),
            "resourceScope": grant.resource_scope,
            "reason": "REVOKED_INTERNAL",
        },
        correlation_id=get_correlation_id(),
    )
    return Response(status_code=204)


@app.post("/internal/v1/grants/auto-provision/{userId}", tags=["internal"])
async def auto_provision_user_grants(
    userId: UUID,
    db: AsyncSession = Depends(get_db),
):
    corr_id = get_correlation_id()
    headers = {"X-Correlation-Id": corr_id}
    async with httpx.AsyncClient(timeout=5.0) as client:
        ctx_resp = await client.get(
            f"{IDENTITY_DIRECTORY_URL}/internal/v1/users/{userId}/context", headers=headers
        )
        if ctx_resp.status_code != 200:
            raise ProblemException(ctx_resp.status_code, "Не удалось получить контекст пользователя")
        ctx = ctx_resp.json()

        eval_resp = await client.post(
            f"{ROLE_POLICY_URL}/internal/v1/policies/evaluate-auto",
            json={
                "userId": ctx["userId"],
                "category": ctx["category"],
                "orgUnitId": ctx["orgUnitId"],
                "courseYear": ctx.get("courseYear"),
                "groupCodes": ctx.get("groupCodes", []),
            },
            headers=headers,
        )
        if eval_resp.status_code != 200:
            raise ProblemException(eval_resp.status_code, "Ошибка вычисления ABAC-политик")
        assignments = eval_resp.json().get("assignments", [])

    created = []
    now = datetime.now(timezone.utc)
    for item in assignments:
        expires_at = now + timedelta(days=int(item["ttlDays"]))
        rec = UserRoleGrantRecord(
            grant_id=str(uuid.uuid4()),
            source_request_id=None,
            user_id=str(userId),
            role_id=item["roleId"],
            role_code=item["roleCode"],
            resource_scope=item["resourceScope"],
            status=GrantStatus.ACTIVE.value,
            granted_at=now,
            expires_at=expires_at,
        )
        db.add(rec)
        created.append(_to_grant(rec).model_dump(mode="json"))
    await db.commit()
    return {"created": created}
