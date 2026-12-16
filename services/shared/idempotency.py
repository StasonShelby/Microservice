from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional
from sqlalchemy import DateTime, Integer, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db_types import JSONType, UUIDStr
from shared.domain_rules import compute_payload_hash
from shared.problem import ProblemException


class IdempotencyBase(DeclarativeBase):
    pass


class IdempotencyKeyRecord(IdempotencyBase):
    __tablename__ = "idempotency_keys"

    idempotency_key: Mapped[str] = mapped_column(UUIDStr, primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(255), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[Any] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


def parse_idempotency_key(raw_key: Optional[str]) -> str:
    if not raw_key:
        raise ProblemException(400, "Отсутствует обязательный заголовок Idempotency-Key")
    try:
        return str(uuid.UUID(raw_key))
    except ValueError as exc:
        raise ProblemException(400, "Заголовок Idempotency-Key должен быть корректным UUID v4") from exc


async def lookup_idempotency(
    session: AsyncSession,
    idempotency_key: str,
    endpoint: str,
    payload: Any,
) -> Optional[tuple[int, Any]]:
    payload_hash = compute_payload_hash(payload)
    res = await session.execute(
        select(IdempotencyKeyRecord).where(
            IdempotencyKeyRecord.idempotency_key == idempotency_key
        )
    )
    rec = res.scalar_one_or_none()
    if rec is None:
        return None
    if rec.endpoint != endpoint or rec.payload_hash != payload_hash:
        raise ProblemException(
            409,
            "Ключ Idempotency-Key уже использовался для другого запроса или с другим телом",
        )
    return int(rec.status_code), rec.response_body


async def store_idempotency(
    session: AsyncSession,
    idempotency_key: str,
    endpoint: str,
    payload: Any,
    status_code: int,
    response_body: Any,
) -> None:
    payload_hash = compute_payload_hash(payload)
    existing = await session.get(IdempotencyKeyRecord, idempotency_key)
    if existing is None:
        session.add(
            IdempotencyKeyRecord(
                idempotency_key=idempotency_key,
                endpoint=endpoint,
                payload_hash=payload_hash,
                status_code=status_code,
                response_body=response_body,
            )
        )
