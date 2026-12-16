from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Query
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError

from app.schemas import (
    AuditLogEntry,
    AuditLogPageResponse,
    DeliveryStatus,
    NotificationChannel,
    NotificationEntry,
    NotificationPageResponse,
)
from shared.auth import AuthUser, require_roles
from shared.context import CorrelationIdMiddleware, configure_logging
from shared.pagination import build_page_meta
from shared.problem import ProblemException, register_problem_handlers

SERVICE_NAME = os.getenv("SERVICE_NAME", "audit-notification-service")
MONGO_URL = os.getenv("MONGO_URL", "mongodb://mongodb:27017")
MONGO_DB = os.getenv("MONGO_DB", "audit_notifications_db")
KAFKA_BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")
SMTP_GATEWAY_URL = os.getenv("SMTP_GATEWAY_URL", "http://wiremock-smtp:8080")

logger = configure_logging(SERVICE_NAME)
mongo_client: Optional[AsyncIOMotorClient] = None
db_handle = None
consumer_task: Optional[asyncio.Task] = None


def _extract_target_user_id(payload: dict[str, Any]) -> Optional[str]:
    for key in ("targetUserId", "userId", "recipientUserId"):
        val = payload.get(key)
        if val:
            return str(val)
    return None


def _build_notification_subject(event_type: str, payload: dict[str, Any]) -> Optional[str]:
    if event_type == "grant.provisioned":
        return f"Права доступа активированы для ресурса {payload.get('resourceScope', '')}"
    if event_type == "access.request.approved":
        return f"Заявка {payload.get('requestId', '')} согласована и выполнена"
    if event_type == "access.request.failed":
        return (
            f"Заявка {payload.get('requestId', '')} не выполнена "
            f"({payload.get('failureCode', 'ERROR')}): {payload.get('failureDetail', '')}"
        )
    if event_type == "access.request.rejected":
        return f"Заявка {payload.get('requestId', '')} отклонена согласующим"
    if event_type == "user.expelled":
        return f"Учётная запись переведена в статус EXPELLED по приказу {payload.get('orderNumber', '')}"
    if event_type == "grant.revoked":
        return f"Грант {payload.get('grantId', '')} отозван ({payload.get('reason', '')})"
    return None


async def _send_via_smtp_mock(recipient_user_id: str, channel: str, subject: str, correlation_id: str) -> DeliveryStatus:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{SMTP_GATEWAY_URL}/v1/notifications/send",
                json={
                    "recipientUserId": recipient_user_id,
                    "channel": channel,
                    "subject": subject,
                    "correlationId": correlation_id,
                },
            )
            return DeliveryStatus.SENT if 200 <= resp.status_code < 300 else DeliveryStatus.FAILED
    except Exception as exc:
        logger.warning("Ошибка отправки через SMTP/Push-шлюз: %s", exc)
        return DeliveryStatus.FAILED


async def process_domain_event(envelope: dict[str, Any]) -> None:
    if db_handle is None:
        return
    event_id = str(envelope.get("eventId") or uuid.uuid4())
    event_type = str(envelope.get("eventType") or "unknown")
    correlation_id = str(envelope.get("correlationId") or uuid.uuid4())
    producer = str(envelope.get("producer") or "unknown")
    occurred_raw = envelope.get("occurredAt")
    try:
        occurred_at = (
            datetime.fromisoformat(str(occurred_raw).replace("Z", "+00:00"))
            if occurred_raw
            else datetime.now(timezone.utc)
        )
    except ValueError:
        occurred_at = datetime.now(timezone.utc)

    payload = envelope.get("payload") or {}
    target_user_id = _extract_target_user_id(payload)

    audit_doc = {
        "auditId": str(uuid.uuid4()),
        "eventId": event_id,
        "correlationId": correlation_id,
        "eventType": event_type,
        "producer": producer,
        "targetUserId": target_user_id,
        "occurredAt": occurred_at,
        "details": payload,
    }
    try:
        await db_handle["audit_logs"].insert_one(audit_doc)
    except DuplicateKeyError:
        return

    subject = _build_notification_subject(event_type, payload)
    if subject and target_user_id:
        channel = NotificationChannel.EMAIL
        delivery_status = await _send_via_smtp_mock(
            target_user_id, channel.value, subject, correlation_id
        )
        notif_doc = {
            "notificationId": str(uuid.uuid4()),
            "recipientUserId": target_user_id,
            "channel": channel.value,
            "subject": subject,
            "deliveryStatus": delivery_status.value,
            "sentAt": datetime.now(timezone.utc),
        }
        await db_handle["notifications"].insert_one(notif_doc)
        logger.info(
            "Аудит + уведомление сохранены: event=%s, user=%s, delivery=%s",
            event_type,
            target_user_id,
            delivery_status.value,
        )


async def _kafka_consumer_loop() -> None:
    if not KAFKA_BOOTSTRAP_SERVERS or KAFKA_BOOTSTRAP_SERVERS == "memory":
        return
    from aiokafka import AIOKafkaConsumer

    topics = [
        "identity.events",
        "policy.events",
        "access-requests.events",
        "grants.events",
    ]
    while True:
        consumer = None
        try:
            consumer = AIOKafkaConsumer(
                *topics,
                bootstrap_servers=KAFKA_BOOTSTRAP_SERVERS,
                group_id="audit-notification-service-group",
                auto_offset_reset="earliest",
                value_deserializer=lambda m: json.loads(m.decode("utf-8")),
            )
            await consumer.start()
            logger.info("Kafka Consumer audit-notification-service подписан на все топики: %s", topics)
            async for msg in consumer:
                try:
                    await process_domain_event(msg.value)
                except Exception as exc:
                    logger.error("Ошибка обработки события аудита: %s", exc)
        except asyncio.CancelledError:
            if consumer is not None:
                await consumer.stop()
            raise
        except Exception as exc:
            logger.warning("Переподключение Kafka Consumer audit-notification-service: %s", exc)
            if consumer is not None:
                await consumer.stop()
            await asyncio.sleep(3)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global mongo_client, db_handle, consumer_task
    mongo_client = AsyncIOMotorClient(MONGO_URL)
    db_handle = mongo_client[MONGO_DB]
    await db_handle["audit_logs"].create_index("eventId", unique=True)
    await db_handle["audit_logs"].create_index("correlationId")
    await db_handle["audit_logs"].create_index("targetUserId")
    await db_handle["notifications"].create_index("recipientUserId")
    consumer_task = asyncio.create_task(_kafka_consumer_loop())
    yield
    if consumer_task is not None:
        consumer_task.cancel()
        try:
            await consumer_task
        except asyncio.CancelledError:
            pass
    if mongo_client is not None:
        mongo_client.close()


app = FastAPI(
    title="audit-notification-service",
    version="1.0.0",
    description="Микросервис неизменяемого аудита ИБ (ФЗ-152) и рассылки уведомлений.",
    lifespan=lifespan,
)
app.add_middleware(CorrelationIdMiddleware)
register_problem_handlers(app)


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/api/v1/audit-logs", response_model=AuditLogPageResponse, tags=["public"])
async def list_audit_logs(
    page: int = Query(default=0, ge=0),
    size: int = Query(default=20, ge=1, le=100),
    correlationId: Optional[UUID] = Query(default=None),
    targetUserId: Optional[UUID] = Query(default=None),
    eventType: Optional[str] = Query(default=None),
    _user: AuthUser = Depends(require_roles("DEAN_STAFF", "SYSTEM_ADMIN")),
):
    query: dict[str, Any] = {}
    if correlationId is not None:
        query["correlationId"] = str(correlationId)
    if targetUserId is not None:
        query["targetUserId"] = str(targetUserId)
    if eventType:
        query["eventType"] = eventType

    total = await db_handle["audit_logs"].count_documents(query)
    cursor = (
        db_handle["audit_logs"]
        .find(query, {"_id": 0})
        .sort("occurredAt", -1)
        .skip(page * size)
        .limit(size)
    )
    docs = await cursor.to_list(length=size)
    items = [AuditLogEntry(**d) for d in docs]
    return AuditLogPageResponse(items=items, meta=build_page_meta(page, size, total))


@app.get("/api/v1/notifications", response_model=NotificationPageResponse, tags=["public"])
async def list_user_notifications(
    recipientUserId: UUID = Query(...),
    page: int = Query(default=0, ge=0),
    size: int = Query(default=20, ge=1, le=100),
    current_user: AuthUser = Depends(
        require_roles("STUDENT", "TEACHER", "METHODIST", "DEAN_STAFF", "SYSTEM_ADMIN")
    ),
):
    if current_user.role not in {"SYSTEM_ADMIN", "DEAN_STAFF"} and current_user.sub != str(
        recipientUserId
    ):
        raise ProblemException(403, "Недостаточно прав для просмотра чужих уведомлений")

    query = {"recipientUserId": str(recipientUserId)}
    total = await db_handle["notifications"].count_documents(query)
    cursor = (
        db_handle["notifications"]
        .find(query, {"_id": 0})
        .sort("sentAt", -1)
        .skip(page * size)
        .limit(size)
    )
    docs = await cursor.to_list(length=size)
    items = [NotificationEntry(**d) for d in docs]
    return NotificationPageResponse(items=items, meta=build_page_meta(page, size, total))
