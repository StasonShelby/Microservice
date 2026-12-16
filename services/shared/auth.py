from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, Optional
from fastapi import Depends, Header

from shared.domain_rules import verify_hs256_jwt
from shared.problem import ProblemException

JWT_SECRET = os.getenv("JWT_SECRET", "edu-portal-super-secret-jwt-key-2026-32bytes")


@dataclass
class AuthUser:
    sub: str
    role: str
    email: str = ""
    name: str = ""


def get_current_user(authorization: Optional[str] = Header(default=None)) -> AuthUser:
    if not authorization or not authorization.startswith("Bearer "):
        raise ProblemException(401, "Отсутствует или недействителен JWT-токен")
    token = authorization.split(" ", 1)[1].strip()
    try:
        claims = verify_hs256_jwt(token, JWT_SECRET)
    except ValueError as exc:
        raise ProblemException(401, f"Отсутствует или недействителен JWT-токен: {exc}") from exc

    sub = claims.get("sub")
    role = claims.get("role")
    if not sub or not role:
        raise ProblemException(401, "JWT-токен не содержит обязательных claims (sub, role)")
    return AuthUser(
        sub=str(sub),
        role=str(role),
        email=str(claims.get("email", "")),
        name=str(claims.get("name", "")),
    )


def require_roles(*allowed_roles: str) -> Callable[[AuthUser], AuthUser]:
    allowed = set(allowed_roles)

    def _checker(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        if user.role not in allowed:
            raise ProblemException(
                403,
                f"Текущая роль пользователя ({user.role}) не разрешает данное действие",
            )
        return user

    return _checker
