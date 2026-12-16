from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, Query
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import (
    AccessRequestRecord,
    Base,
    OutboxEventRecord,
    ProcessedEventRecord,
)
from app.schemas import (
    AccessRequest,
    AccessRequestPageResponse,
    ApprovalDecisionRequest,
    CreateAccessRequest,
    RequestStatus,
)
from shared.auth import AuthUser, require_roles
from shared.context import CorrelationIdMiddleware, configure_logging, get_correlation_id
from shared.domain_rules import can_transition_request_status
from shared.events import KafkaEventBus, build_event_envelope
from shared.idempotency import (
    IdempotencyBase,
    lookup_idempotency,
    parse_idempotency_key,
    store_idempotency,
)
from shared.pagination import build_page_meta
from shared.problem import ProblemException, register_problem_handlers

SERVICE_NAME = os.getenv("SERVICE_NAME", "access-request-service")
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+asyncpg://edu_user:edu_pass@postgres:5432/requests_db"
)
KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")
IDENTITY_DIRECTORY_URL = os.getenv(
    "IDENTITY_DIRECTORY_URL", "http://identity-directory-service:8080"
)
ROLE_POLICY_URL = os.getenv("ROLE_POLICY_URL", "http://role-policy-service:8080")
PERMISSION_GRANT_URL = os.getenv(
    "PERMISSION_GRANT_URL", "http://permission-grant-service:8080"
)

logger = configure_logging(SERVICE_NAME)
engine = create_async_engine(DATABASE_URL, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
event_bus = KafkaEventBus(SERVICE_NAME)
outbox_task: Optional[asyncio.Task] = None
consumer_task: Optional[asyncio.Task] = None


def _to_schema(r: AccessRequestRecord) -> AccessRequest:
    return AccessRequest(
        requestId=UUID(str(r.request_id)),
        targetUserId=UUID(str(r.target_user_id)),
        roleId=UUID(str(r.role_id)),
        resourceScope=r.resource_scope,
        durationDays=r.duration_days,
        status=RequestStatus(r.status),
        failureReason=r.failure_reason,
        createdAt=r.created_at,
    )


def _enqueue_outbox(
    db: AsyncSession,
    topic: str,
    partition_key: str,
    event_type: str,
    payload: dict,
    correlation_id: str,
) -> OutboxEventRecord:
    envelope = build_event_envelope(
        event_type=event_type,
        producer=SERVICE_NAME,
        payload=payload,
        correlation_id=correlation_id,
    )
    rec = OutboxEventRecord(
        event_id=envelope["eventId"],
        topic=topic,
        partition_key=partition_key,
        event_type=event_type,
        envelope=envelope,
        published=False,
    )
    db.add(rec)
    return rec


async def _flush_outbox_once() -> None:
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(OutboxEventRecord)
                .where(OutboxEventRecord.published.is_(False))
                .order_by(OutboxEventRecord.created_at.asc())
                .limit(50)
            )
        ).scalars().all()
        for rec in rows:
            try:
                await event_bus.publish_envelope(rec.topic, rec.partition_key, rec.envelope)
                rec.published = True
                rec.published_at = datetime.now(timezone.utc)
            except Exception as exc:
                logger.warning("Ошибка публикации Outbox-события %s: %s", rec.event_id, exc)
        if rows:
            await db.commit()


async def _outbox_relay_loop() -> None:
    while True:
        try:
            await _flush_outbox_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Ошибка Outbox Relay Loop: %s", exc)
        await asyncio.sleep(0.5)


async def _finalize_request_success(
    db: AsyncSession, req: AccessRequestRecord, grant_id: Optional[str], corr_id: str
) -> None:
    if req.status == RequestStatus.APPROVED_AND_ACTIVE.value:
        return
    if not can_transition_request_status(req.status, RequestStatus.APPROVED_AND_ACTIVE.value):
        return
    req.status = RequestStatus.APPROVED_AND_ACTIVE.value
    req.failure_reason = None
    req.updated_at = datetime.now(timezone.utc)
    _enqueue_outbox(
        db=db,
        topic="access-requests.events",
        partition_key=str(req.request_id),
        event_type="access.request.approved",
        payload={
            "requestId": str(req.request_id),
            "targetUserId": str(req.target_user_id),
            "roleId": str(req.role_id),
            "resourceScope": req.resource_scope,
            "grantId": grant_id,
        },
        correlation_id=corr_id,
    )


async def _compensate_request_failure(
    db: AsyncSession,
    req: AccessRequestRecord,
    failure_code: str,
    failure_detail: str,
    corr_id: str,
) -> None:
    if req.status == RequestStatus.PROVISIONING_FAILED.value:
        return
    if not can_transition_request_status(req.status, RequestStatus.PROVISIONING_FAILED.value):
        return
    req.status = RequestStatus.PROVISIONING_FAILED.value
    req.failure_reason = f"{failure_code}: {failure_detail}"
    req.updated_at = datetime.now(timezone.utc)
    _enqueue_outbox(
        db=db,
        topic="access-requests.events",
        partition_key=str(req.request_id),
        event_type="access.request.failed",
        payload={
            "requestId": str(req.request_id),
            "targetUserId": str(req.target_user_id),
            "roleId": str(req.role_id),
            "failureCode": failure_code,
            "failureDetail": failure_detail,
        },
        correlation_id=corr_id,
    )


async def run_provisioning_saga(request_id: str, correlation_id: str) -> None:
    headers = {"X-Correlation-Id": correlation_id}
    async with SessionLocal() as db:
        req = await db.get(AccessRequestRecord, request_id)
        if req is None or req.status != RequestStatus.PROVISIONING.value:
            return
        target_user_id = str(req.target_user_id)
        role_id = str(req.role_id)
        resource_scope = req.resource_scope
        duration_days = req.duration_days

    async with httpx.AsyncClient(timeout=8.0) as client:
        try:
            ctx_resp = await client.get(
                f"{IDENTITY_DIRECTORY_URL}/internal/v1/users/{target_user_id}/context",
                headers=headers,
            )
        except Exception as exc:
            async with SessionLocal() as db:
                req = await db.get(AccessRequestRecord, request_id)
                if req:
                    await _compensate_request_failure(
                        db, req, "IDENTITY_UNAVAILABLE", str(exc), correlation_id
                    )
                    await db.commit()
            return

        if ctx_resp.status_code != 200:
            async with SessionLocal() as db:
                req = await db.get(AccessRequestRecord, request_id)
                if req:
                    await _compensate_request_failure(
                        db, req, "USER_NOT_FOUND", "Пользователь не найден при активации прав", correlation_id
                    )
                    await db.commit()
            return

        ctx = ctx_resp.json()
        if ctx.get("status") != "ACTIVE":
            async with SessionLocal() as db:
                req = await db.get(AccessRequestRecord, request_id)
                if req:
                    await _compensate_request_failure(
                        db,
                        req,
                        "USER_NOT_ACTIVE",
                        f"Статус пользователя изменился на {ctx.get('status')}",
                        correlation_id,
                    )
                    await db.commit()
            return

        try:
            val_resp = await client.get(
                f"{ROLE_POLICY_URL}/internal/v1/roles/{role_id}/validation",
                params={"userCategory": ctx["category"]},
                headers=headers,
            )
        except Exception as exc:
            async with SessionLocal() as db:
                req = await db.get(AccessRequestRecord, request_id)
                if req:
                    await _compensate_request_failure(
                        db, req, "POLICY_UNAVAILABLE", str(exc), correlation_id
                    )
                    await db.commit()
            return

        if val_resp.status_code != 200 or not val_resp.json().get("valid"):
            async with SessionLocal() as db:
                req = await db.get(AccessRequestRecord, request_id)
                if req:
                    await _compensate_request_failure(
                        db, req, "ROLE_INVALID", "Роль невалидна или деактивирована", correlation_id
                    )
                    await db.commit()
            return

        role_val = val_resp.json()

        grant_payload = {
            "sourceRequestId": request_id,
            "userId": target_user_id,
            "roleId": role_id,
            "roleCode": role_val["roleCode"],
            "resourceScope": resource_scope,
            "durationDays": duration_days,
            "incompatibleRoleCodes": role_val.get("incompatibleRoleCodes", []),
        }
        grant_headers = {
            "X-Correlation-Id": correlation_id,
            "Idempotency-Key": request_id,
        }

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                grant_resp = await client.post(
                    f"{PERMISSION_GRANT_URL}/internal/v1/grants",
                    json=grant_payload,
                    headers=grant_headers,
                )
            except Exception as exc:
                logger.warning("Попытка %d выдачи гранта для %s не удалась: %s", attempt, request_id, exc)
                async with SessionLocal() as db:
                    req = await db.get(AccessRequestRecord, request_id)
                    if req and attempt < max_attempts:
                        req.status = RequestStatus.PROVISIONING_RETRY_PENDING.value
                        await db.commit()
                    elif req:
                        await _compensate_request_failure(
                            db, req, "PROVISIONING_TIMEOUT", f"Сбой связи с permission-grant-service: {exc}", correlation_id
                        )
                        await db.commit()
                        return
                await asyncio.sleep(attempt)
                continue

            if grant_resp.status_code == 201:
                grant_data = grant_resp.json()
                async with SessionLocal() as db:
                    req = await db.get(AccessRequestRecord, request_id)
                    if req:
                        await _finalize_request_success(
                            db, req, grant_data.get("grantId"), correlation_id
                        )
                        await db.commit()
                return

            if grant_resp.status_code in (400, 409, 422):
                err_detail = grant_resp.text
                try:
                    err_detail = grant_resp.json().get("detail", err_detail)
                except Exception:
                    pass
                failure_code = "SOD_CONFLICT" if grant_resp.status_code == 409 else "PROVISIONING_REJECTED"
                async with SessionLocal() as db:
                    req = await db.get(AccessRequestRecord, request_id)
                    if req:
                        await _compensate_request_failure(
                            db, req, failure_code, err_detail, correlation_id
                        )
                        await db.commit()
                return

            async with SessionLocal() as db:
                req = await db.get(AccessRequestRecord, request_id)
                if req and attempt < max_attempts:
                    req.status = RequestStatus.PROVISIONING_RETRY_PENDING.value
                    await db.commit()
                elif req:
                    await _compensate_request_failure(
                        db,
                        req,
                        "PROVISIONING_INTERNAL_ERROR",
                        f"permission-grant-service вернул HTTP {grant_resp.status_code}",
                        correlation_id,
                    )
                    await db.commit()
                    return
            await asyncio.sleep(attempt)


async def _handle_kafka_event(envelope: dict) -> None:
    event_id = envelope.get("eventId")
    event_type = envelope.get("eventType")
    correlation_id = envelope.get("correlationId") or str(uuid.uuid4())
    payload = envelope.get("payload") or {}
    if not event_id or not event_type:
        return

    async with SessionLocal() as db:
        if await db.get(ProcessedEventRecord, str(event_id)) is not None:
            return

        if event_type == "grant.provisioned":
            req_id = payload.get("sourceRequestId")
            if req_id:
                req = await db.get(AccessRequestRecord, str(req_id))
                if req is not None:
                    await _finalize_request_success(db, req, payload.get("grantId"), correlation_id)
        elif event_type == "grant.provisioning.failed":
            req_id = payload.get("sourceRequestId")
            if req_id:
                req = await db.get(AccessRequestRecord, str(req_id))
                if req is not None:
                    await _compensate_request_failure(
                        db,
                        req,
                        payload.get("reason", "SOD_CONFLICT"),
                        payload.get("detail", "Конфликт матрицы SoD"),
                        correlation_id,
                    )
        elif event_type == "user.expelled":
            user_id = str(payload.get("userId", ""))
            if user_id:
                cancellable = [
                    RequestStatus.PENDING_APPROVAL.value,
                    RequestStatus.PROVISIONING.value,
                    RequestStatus.PROVISIONING_RETRY_PENDING.value,
                ]
                reqs = (
                    await db.execute(
                        select(AccessRequestRecord).where(
                            AccessRequestRecord.target_user_id == user_id,
                            AccessRequestRecord.status.in_(cancellable),
                        )
                    )
                ).scalars().all()
                for req in reqs:
                    req.status = RequestStatus.CANCELLED_USER_EXPELLED.value
                    req.failure_reason = f"Отмена по приказу об отчислении {payload.get('orderNumber', '')}"
                    req.updated_at = datetime.now(timezone.utc)
                logger.info(
                    "По user.expelled отменено %d заявок пользователя %s", len(reqs), user_id
                )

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
                "grants.events",
                "identity.events",
                bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
                group_id="access-request-service-group",
                auto_offset_reset="earliest",
                value_deserializer=lambda m: json.loads(m.decode("utf-8")),
            )
            await consumer.start()
            logger.info("Kafka Consumer access-request-service запущен (grants.events, identity.events)")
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
            logger.warning("Переподключение Kafka Consumer access-request-service: %s", exc)
            if consumer is not None:
                await consumer.stop()
            await asyncio.sleep(3)


async def get_db():
    async with SessionLocal() as session:
        yield session


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global outbox_task, consumer_task
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(IdempotencyBase.metadata.create_all)
    await event_bus.start()
    outbox_task = asyncio.create_task(_outbox_relay_loop())
    consumer_task = asyncio.create_task(_kafka_consumer_loop())
    yield
    for task in (outbox_task, consumer_task):
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    await event_bus.stop()
    await engine.dispose()


app = FastAPI(
    title="access-request-service",
    version="1.0.0",
    description="Микросервис заявок на доступ и оркестратор распределённой Саги.",
    lifespan=lifespan,
)
app.add_middleware(CorrelationIdMiddleware)
register_problem_handlers(app)


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.post("/api/v1/access-requests", response_model=AccessRequest, status_code=201, tags=["public"])
async def create_access_request(
    body: CreateAccessRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = "POST /api/v1/access-requests"
    payload_dict = body.model_dump(mode="json")

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    corr_id = get_correlation_id()
    headers = {"X-Correlation-Id": corr_id}

    async with httpx.AsyncClient(timeout=5.0) as client:
        ctx_resp = await client.get(
            f"{IDENTITY_DIRECTORY_URL}/internal/v1/users/{body.targetUserId}/context",
            headers=headers,
        )
        if ctx_resp.status_code == 404:
            raise ProblemException(404, f"Целевой пользователь {body.targetUserId} не найден")
        if ctx_resp.status_code != 200:
            raise ProblemException(500, "Ошибка обращения к identity-directory-service")
        user_ctx = ctx_resp.json()
        if user_ctx.get("status") != "ACTIVE":
            raise ProblemException(
                422,
                f"Нельзя создать заявку для пользователя в статусе {user_ctx.get('status')}",
            )

        val_resp = await client.get(
            f"{ROLE_POLICY_URL}/internal/v1/roles/{body.roleId}/validation",
            params={"userCategory": user_ctx["category"]},
            headers=headers,
        )
        if val_resp.status_code == 404:
            raise ProblemException(404, f"Роль {body.roleId} не найдена")
        if val_resp.status_code == 422:
            raise ProblemException(422, "Указанная роль деактивирована")
        if val_resp.status_code != 200:
            raise ProblemException(500, "Ошибка обращения к role-policy-service")
        role_val = val_resp.json()
        if not role_val.get("valid"):
            raise ProblemException(
                422,
                f"Роль {role_val.get('roleCode')} недопустима для категории {user_ctx['category']}",
            )
        max_days = role_val.get("maxDurationDays")
        if max_days is not None and body.durationDays > int(max_days):
            raise ProblemException(
                422,
                f"Запрошенная длительность ({body.durationDays} дн.) превышает лимит роли ({max_days} дн.)",
            )

    dup = (
        await db.execute(
            select(AccessRequestRecord).where(
                AccessRequestRecord.target_user_id == str(body.targetUserId),
                AccessRequestRecord.role_id == str(body.roleId),
                AccessRequestRecord.resource_scope == body.resourceScope,
                AccessRequestRecord.status.in_(
                    [
                        RequestStatus.PENDING_APPROVAL.value,
                        RequestStatus.PROVISIONING.value,
                        RequestStatus.PROVISIONING_RETRY_PENDING.value,
                    ]
                ),
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise ProblemException(
            409,
            "Для указанного пользователя, роли и ресурса уже существует незавершённая заявка",
        )

    now = datetime.now(timezone.utc)
    rec = AccessRequestRecord(
        request_id=str(uuid.uuid4()),
        target_user_id=str(body.targetUserId),
        role_id=str(body.roleId),
        resource_scope=body.resourceScope,
        duration_days=body.durationDays,
        justification=body.justification,
        status=RequestStatus.PENDING_APPROVAL.value,
        correlation_id=corr_id,
        created_at=now,
        updated_at=now,
    )
    db.add(rec)
    resp_json = _to_schema(rec).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 201, resp_json)
    await db.commit()
    return JSONResponse(status_code=201, content=resp_json)


@app.get("/api/v1/access-requests", response_model=AccessRequestPageResponse, tags=["public"])
async def list_access_requests(
    page: int = Query(default=0, ge=0),
    size: int = Query(default=20, ge=1, le=100),
    status: Optional[RequestStatus] = Query(default=None),
    targetUserId: Optional[UUID] = Query(default=None),
    current_user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(AccessRequestRecord)
    count_stmt = select(func.count()).select_from(AccessRequestRecord)

    if current_user.role == "STUDENT":
        stmt = stmt.where(AccessRequestRecord.target_user_id == current_user.sub)
        count_stmt = count_stmt.where(AccessRequestRecord.target_user_id == current_user.sub)
    elif targetUserId is not None:
        stmt = stmt.where(AccessRequestRecord.target_user_id == str(targetUserId))
        count_stmt = count_stmt.where(AccessRequestRecord.target_user_id == str(targetUserId))

    if status is not None:
        stmt = stmt.where(AccessRequestRecord.status == status.value)
        count_stmt = count_stmt.where(AccessRequestRecord.status == status.value)

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = (
        await db.execute(
            stmt.order_by(AccessRequestRecord.created_at.desc()).offset(page * size).limit(size)
        )
    ).scalars().all()
    return AccessRequestPageResponse(
        items=[_to_schema(r) for r in rows],
        meta=build_page_meta(page, size, total),
    )


@app.get("/api/v1/access-requests/{requestId}", response_model=AccessRequest, tags=["public"])
async def get_access_request_by_id(
    requestId: UUID,
    current_user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
    db: AsyncSession = Depends(get_db),
):
    rec = await db.get(AccessRequestRecord, str(requestId))
    if rec is None:
        raise ProblemException(404, f"Заявка {requestId} не найдена")
    if current_user.role == "STUDENT" and str(rec.target_user_id) != current_user.sub:
        raise ProblemException(403, "Недостаточно прав для просмотра чужой заявки")
    return _to_schema(rec)


@app.post(
    "/api/v1/access-requests/{requestId}/approve",
    response_model=AccessRequest,
    status_code=202,
    tags=["public"],
)
async def approve_access_request(
    requestId: UUID,
    background_tasks: BackgroundTasks,
    body: Optional[ApprovalDecisionRequest] = None,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    current_user: AuthUser = Depends(require_roles("DEAN_STAFF", "SYSTEM_ADMIN")),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = f"POST /api/v1/access-requests/{requestId}/approve"
    payload_dict = body.model_dump(mode="json") if body else {}

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    rec = await db.get(AccessRequestRecord, str(requestId))
    if rec is None:
        raise ProblemException(404, f"Заявка {requestId} не найдена")
    if str(rec.target_user_id) == current_user.sub:
        raise ProblemException(403, "Нельзя согласовывать заявку самому себе (принцип 4 глаз)")
    if rec.status != RequestStatus.PENDING_APPROVAL.value:
        raise ProblemException(
            409,
            f"Невозможно согласовать заявку в статусе {rec.status}",
        )

    corr_id = get_correlation_id()
    rec.status = RequestStatus.PROVISIONING.value
    rec.decision_comment = body.comment if body else None
    rec.correlation_id = corr_id
    rec.updated_at = datetime.now(timezone.utc)

    resp_json = _to_schema(rec).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 202, resp_json)
    await db.commit()

    background_tasks.add_task(run_provisioning_saga, str(requestId), corr_id)
    return JSONResponse(status_code=202, content=resp_json)


@app.post(
    "/api/v1/access-requests/{requestId}/reject",
    response_model=AccessRequest,
    status_code=200,
    tags=["public"],
)
async def reject_access_request(
    requestId: UUID,
    body: ApprovalDecisionRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    _user: AuthUser = Depends(require_roles("DEAN_STAFF", "SYSTEM_ADMIN")),
    db: AsyncSession = Depends(get_db),
):
    idem_key = parse_idempotency_key(idempotency_key)
    endpoint = f"POST /api/v1/access-requests/{requestId}/reject"
    payload_dict = body.model_dump(mode="json")

    cached = await lookup_idempotency(db, idem_key, endpoint, payload_dict)
    if cached is not None:
        status_code, resp_body = cached
        return JSONResponse(status_code=status_code, content=resp_body)

    rec = await db.get(AccessRequestRecord, str(requestId))
    if rec is None:
        raise ProblemException(404, f"Заявка {requestId} не найдена")
    if rec.status != RequestStatus.PENDING_APPROVAL.value:
        raise ProblemException(409, f"Невозможно отклонить заявку в статусе {rec.status}")

    corr_id = get_correlation_id()
    rec.status = RequestStatus.REJECTED.value
    rec.decision_comment = body.comment
    rec.failure_reason = body.comment
    rec.updated_at = datetime.now(timezone.utc)

    _enqueue_outbox(
        db=db,
        topic="access-requests.events",
        partition_key=str(requestId),
        event_type="access.request.rejected",
        payload={
            "requestId": str(requestId),
            "targetUserId": str(rec.target_user_id),
            "roleId": str(rec.role_id),
            "comment": body.comment or "",
        },
        correlation_id=corr_id,
    )

    resp_json = _to_schema(rec).model_dump(mode="json")
    await store_idempotency(db, idem_key, endpoint, payload_dict, 200, resp_json)
    await db.commit()
    return JSONResponse(status_code=200, content=resp_json)
