from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from shared.context import get_correlation_id

logger = logging.getLogger("shared.events")


def build_event_envelope(
    event_type: str,
    producer: str,
    payload: dict[str, Any],
    correlation_id: Optional[str] = None,
    schema_version: int = 1,
) -> dict[str, Any]:
    return {
        "eventId": str(uuid.uuid4()),
        "eventType": event_type,
        "schemaVersion": schema_version,
        "occurredAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "correlationId": correlation_id or get_correlation_id(),
        "producer": producer,
        "payload": payload,
    }


class KafkaEventBus:
    def __init__(self, service_name: str, bootstrap_servers: Optional[str] = None):
        self.service_name = service_name
        self.bootstrap_servers = (
            bootstrap_servers
            if bootstrap_servers is not None
            else os.getenv("KAFKA_BOOTSTRAP_SERVERS", "")
        )
        self._producer = None
        self.published_events: list[tuple[str, str, dict[str, Any]]] = []

    async def start(self) -> None:
        if not self.bootstrap_servers or self.bootstrap_servers == "memory":
            logger.info("KafkaEventBus работает в in-memory режиме")
            return
        from aiokafka import AIOKafkaProducer

        for attempt in range(1, 31):
            try:
                self._producer = AIOKafkaProducer(
                    bootstrap_servers=self.bootstrap_servers,
                    value_serializer=lambda v: json.dumps(v, ensure_ascii=False, default=str).encode("utf-8"),
                    key_serializer=lambda k: k.encode("utf-8") if k is not None else None,
                )
                await self._producer.start()
                logger.info("Подключение к Apache Kafka (%s) установлено", self.bootstrap_servers)
                return
            except Exception as exc:
                logger.warning("Попытка %d подключения к Kafka не удалась: %s", attempt, exc)
                self._producer = None
                await asyncio.sleep(2)
        logger.error("Не удалось подключиться к Kafka после 30 попыток")

    async def stop(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None

    async def publish_envelope(self, topic: str, key: str, envelope: dict[str, Any]) -> dict[str, Any]:
        self.published_events.append((topic, key, envelope))
        if self._producer is not None:
            await self._producer.send_and_wait(topic, value=envelope, key=key)
            logger.info(
                "Опубликовано событие %s в топик %s (key=%s, eventId=%s, correlationId=%s)",
                envelope.get("eventType"),
                topic,
                key,
                envelope.get("eventId"),
                envelope.get("correlationId"),
            )
        return envelope

    async def publish(
        self,
        topic: str,
        key: str,
        event_type: str,
        payload: dict[str, Any],
        correlation_id: Optional[str] = None,
    ) -> dict[str, Any]:
        envelope = build_event_envelope(
            event_type=event_type,
            producer=self.service_name,
            payload=payload,
            correlation_id=correlation_id,
        )
        return await self.publish_envelope(topic, key, envelope)
