from __future__ import annotations

from sqlalchemy import JSON, String
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID

UUIDStr = PG_UUID(as_uuid=False).with_variant(String(36), "sqlite")
JSONType = JSON().with_variant(JSONB, "postgresql")
