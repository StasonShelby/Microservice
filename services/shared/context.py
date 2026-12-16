from __future__ import annotations

import contextvars
import logging
import uuid
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

correlation_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id", default=""
)


def get_correlation_id() -> str:
    val = correlation_id_ctx.get()
    if not val:
        val = str(uuid.uuid4())
        correlation_id_ctx.set(val)
    return val


class CorrelationIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get("X-Correlation-Id")
        try:
            corr_id = str(uuid.UUID(incoming)) if incoming else str(uuid.uuid4())
        except ValueError:
            corr_id = str(uuid.uuid4())
        token = correlation_id_ctx.set(corr_id)
        try:
            response = await call_next(request)
            response.headers["X-Correlation-Id"] = corr_id
            return response
        finally:
            correlation_id_ctx.reset(token)


def configure_logging(service_name: str) -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format=f"%(asctime)s | {service_name} | %(levelname)s | %(message)s",
    )
    return logging.getLogger(service_name)
