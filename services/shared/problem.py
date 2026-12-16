from __future__ import annotations

from typing import Optional
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from shared.context import get_correlation_id

ERROR_TYPE_BASE = "https://api.edu-portal.ru/errors"

STATUS_META: dict[int, tuple[str, str]] = {
    400: (f"{ERROR_TYPE_BASE}/bad-request", "Некорректные параметры запроса"),
    401: (f"{ERROR_TYPE_BASE}/unauthorized", "Пользователь не аутентифицирован"),
    403: (f"{ERROR_TYPE_BASE}/forbidden", "Недостаточно прав для выполнения операции"),
    404: (f"{ERROR_TYPE_BASE}/not-found", "Запрашиваемый ресурс не найден"),
    409: (f"{ERROR_TYPE_BASE}/conflict", "Конфликт состояния или нарушение бизнес-ограничений"),
    422: (f"{ERROR_TYPE_BASE}/unprocessable-entity", "Семантическая ошибка бизнес-логики"),
    500: (f"{ERROR_TYPE_BASE}/internal-error", "Внутренняя ошибка сервера"),
}


class FieldError(BaseModel):
    field: str
    message: str


class ProblemDetail(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    instance: Optional[str] = None
    traceId: Optional[str] = None
    errors: Optional[list[FieldError]] = None


class ProblemException(Exception):
    def __init__(
        self,
        status: int,
        detail: str,
        title: Optional[str] = None,
        error_type: Optional[str] = None,
        errors: Optional[list[FieldError]] = None,
    ):
        default_type, default_title = STATUS_META.get(
            status, (f"{ERROR_TYPE_BASE}/internal-error", "Ошибка сервиса")
        )
        self.status = status
        self.detail = detail
        self.title = title or default_title
        self.error_type = error_type or default_type
        self.errors = errors
        super().__init__(detail)


def problem_response(
    status: int,
    detail: str,
    instance: Optional[str] = None,
    title: Optional[str] = None,
    error_type: Optional[str] = None,
    errors: Optional[list[FieldError]] = None,
) -> JSONResponse:
    default_type, default_title = STATUS_META.get(
        status, (f"{ERROR_TYPE_BASE}/internal-error", "Ошибка сервиса")
    )
    body = ProblemDetail(
        type=error_type or default_type,
        title=title or default_title,
        status=status,
        detail=detail,
        instance=instance,
        traceId=get_correlation_id(),
        errors=errors,
    )
    return JSONResponse(
        status_code=status,
        content=body.model_dump(exclude_none=True),
        media_type="application/problem+json",
    )


def register_problem_handlers(app: FastAPI) -> None:
    @app.exception_handler(ProblemException)
    async def handle_problem(request: Request, exc: ProblemException):
        return problem_response(
            status=exc.status,
            detail=exc.detail,
            instance=str(request.url.path),
            title=exc.title,
            error_type=exc.error_type,
            errors=exc.errors,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError):
        field_errors = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", []) if x != "body")
            field_errors.append(FieldError(field=loc or "request", message=err.get("msg", "Invalid value")))
        return problem_response(
            status=400,
            detail="Некорректный формат входных параметров",
            instance=str(request.url.path),
            error_type=f"{ERROR_TYPE_BASE}/validation-error",
            title="Ошибка валидации входных данных",
            errors=field_errors,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exc(request: Request, exc: StarletteHTTPException):
        return problem_response(
            status=exc.status_code,
            detail=str(exc.detail),
            instance=str(request.url.path),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception):
        return problem_response(
            status=500,
            detail=f"Непредвиденная внутренняя ошибка микросервиса: {exc}",
            instance=str(request.url.path),
        )
