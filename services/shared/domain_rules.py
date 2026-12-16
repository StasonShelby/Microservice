from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Iterable, Optional


def compute_payload_hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def create_hs256_jwt(payload: dict[str, Any], secret: str) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_hs256_jwt(token: str, secret: str, now_ts: Optional[int] = None) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Некорректная структура JWT-токена")
    h_b64, p_b64, s_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        signature = _b64url_decode(s_b64)
    except Exception as exc:
        raise ValueError("Невозможно декодировать JWT-токен") from exc

    if header.get("alg") != "HS256":
        raise ValueError("Неподдерживаемый алгоритм подписи JWT")

    expected_sig = hmac.new(
        secret.encode("utf-8"),
        f"{h_b64}.{p_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(signature, expected_sig):
        raise ValueError("Недействительная подпись JWT-токена")

    exp = payload.get("exp")
    current_time = int(time.time()) if now_ts is None else now_ts
    if exp is not None and int(exp) < current_time:
        raise ValueError("Срок действия JWT-токена истёк")

    return payload


def scopes_overlap(scope_a: str, scope_b: str) -> bool:
    return scope_a == scope_b or scope_a == "*" or scope_b == "*"


def check_sod_conflict(
    new_role_code: str,
    new_resource_scope: str,
    new_incompatible_role_codes: Iterable[str],
    active_grants: Iterable[dict[str, Any]],
) -> Optional[str]:
    incompatible_set = set(new_incompatible_role_codes or [])
    for grant in active_grants:
        if grant.get("status") != "ACTIVE":
            continue
        existing_scope = grant.get("resourceScope") or grant.get("resource_scope", "")
        if not scopes_overlap(new_resource_scope, existing_scope):
            continue
        existing_role_code = grant.get("roleCode") or grant.get("role_code", "")
        existing_incompatible = set(
            grant.get("incompatibleRoleCodes") or grant.get("incompatible_role_codes") or []
        )
        if existing_role_code in incompatible_set or new_role_code in existing_incompatible:
            return (
                f"Нарушение матрицы SoD: роль {new_role_code} несовместима с активной ролью "
                f"{existing_role_code} в области {existing_scope}"
            )
    return None


ALLOWED_REQUEST_TRANSITIONS: dict[str, set[str]] = {
    "PENDING_APPROVAL": {"PROVISIONING", "REJECTED", "CANCELLED_USER_EXPELLED"},
    "PROVISIONING": {
        "APPROVED_AND_ACTIVE",
        "PROVISIONING_RETRY_PENDING",
        "PROVISIONING_FAILED",
        "CANCELLED_USER_EXPELLED",
    },
    "PROVISIONING_RETRY_PENDING": {
        "PROVISIONING",
        "APPROVED_AND_ACTIVE",
        "PROVISIONING_FAILED",
        "CANCELLED_USER_EXPELLED",
    },
    "APPROVED_AND_ACTIVE": set(),
    "REJECTED": set(),
    "PROVISIONING_FAILED": set(),
    "CANCELLED_USER_EXPELLED": set(),
}


def can_transition_request_status(current_status: str, next_status: str) -> bool:
    if current_status == next_status:
        return True
    return next_status in ALLOWED_REQUEST_TRANSITIONS.get(current_status, set())


def evaluate_abac_rules(
    category: str,
    org_unit_id: str,
    course_year: Optional[int],
    group_codes: Optional[list[str]],
    role_catalog: dict[str, str],
) -> list[dict[str, Any]]:
    assignments: list[dict[str, Any]] = []
    if category == "STUDENT" and "STUDENT" in role_catalog:
        for group_code in group_codes or []:
            assignments.append(
                {
                    "roleId": role_catalog["STUDENT"],
                    "roleCode": "STUDENT",
                    "resourceScope": f"lms:group:{group_code.lower()}",
                    "ttlDays": 365,
                }
            )
        if not assignments:
            assignments.append(
                {
                    "roleId": role_catalog["STUDENT"],
                    "roleCode": "STUDENT",
                    "resourceScope": f"lms:org:{org_unit_id}",
                    "ttlDays": 365,
                }
            )
    elif category in {"DEAN_STAFF", "METHODIST"} and "DEAN_GRADE_AUDITOR" in role_catalog:
        assignments.append(
            {
                "roleId": role_catalog["DEAN_GRADE_AUDITOR"],
                "roleCode": "DEAN_GRADE_AUDITOR",
                "resourceScope": f"grades:org:{org_unit_id}",
                "ttlDays": 30,
            }
        )
    return assignments
