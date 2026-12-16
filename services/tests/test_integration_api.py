from __future__ import annotations

import importlib
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

SERVICES_DIR = Path(__file__).resolve().parents[1]
if str(SERVICES_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICES_DIR))

from shared.domain_rules import create_hs256_jwt

JWT_SECRET = "edu-portal-super-secret-jwt-key-2026-32bytes"


def _make_auth_header(role: str, sub: str) -> dict[str, str]:
    token = create_hs256_jwt(
        {"iss": "edu-portal-key", "sub": sub, "role": role, "exp": 1924905600},
        JWT_SECRET,
    )
    return {"Authorization": f"Bearer {token}"}


def _load_service_module(service_folder: str, db_url: str):
    os.environ["DATABASE_URL"] = db_url
    os.environ["KAFKA_BOOTSTRAP_SERVERS"] = "memory"
    os.environ["REDIS_URL"] = ""
    os.environ["JWT_SECRET"] = JWT_SECRET

    service_path = str(SERVICES_DIR / service_folder)
    for mod_name in list(sys.modules.keys()):
        if mod_name == "app" or mod_name.startswith("app."):
            del sys.modules[mod_name]
    sys.path = [p for p in sys.path if not p.endswith("-service")]
    sys.path.insert(0, service_path)
    return importlib.import_module("app.main")


@pytest.mark.asyncio
async def test_identity_directory_idempotency_and_expelled_event(tmp_path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'identity.db'}"
    mod = _load_service_module("identity-directory-service", db_url)
    from app.models import Base, UserRecord
    from shared.idempotency import IdempotencyBase

    async with mod.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(IdempotencyBase.metadata.create_all)

    user_id = "11111111-1111-4111-8111-111111111111"
    async with mod.SessionLocal() as db:
        db.add(
            UserRecord(
                user_id=user_id,
                full_name="Соколов Артём Андреевич",
                email="a.sokolov@edu-portal.ru",
                category="STUDENT",
                status="ACTIVE",
                org_unit_id="22222222-2222-4222-8222-222222222222",
                org_unit_name="ИКТИБ",
                department_code="MOPEVM",
                course_year=4,
                group_ids=["33333333-3333-4333-8333-333333333333"],
                group_codes=["КТбо4-8"],
            )
        )
        await db.commit()

    transport = httpx.ASGITransport(app=mod.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_unauth = await client.get("/api/v1/users")
        assert r_unauth.status_code == 401
        assert r_unauth.headers["content-type"].startswith("application/problem+json")

        r_ctx = await client.get(f"/internal/v1/users/{user_id}/context")
        assert r_ctx.status_code == 200
        assert r_ctx.json()["status"] == "ACTIVE"

        idem = str(uuid.uuid4())
        dean_headers = _make_auth_header("DEAN_STAFF", "99999999-9999-4999-8999-999999999999")
        dean_headers["Idempotency-Key"] = idem
        payload = {"status": "EXPELLED", "orderNumber": "ПР-2026-1142", "reason": "Тест"}

        r1 = await client.patch(f"/api/v1/users/{user_id}/status", json=payload, headers=dean_headers)
        assert r1.status_code == 200
        assert len(mod.event_bus.published_events) == 1
        assert mod.event_bus.published_events[0][2]["eventType"] == "user.expelled"

        r2 = await client.patch(f"/api/v1/users/{user_id}/status", json=payload, headers=dean_headers)
        assert r2.status_code == 200
        assert len(mod.event_bus.published_events) == 1

        r3 = await client.patch(
            f"/api/v1/users/{user_id}/status",
            json={"status": "ACTIVE", "orderNumber": "ПР-2026-9999"},
            headers=dean_headers,
        )
        assert r3.status_code == 409
        assert r3.headers["content-type"].startswith("application/problem+json")

    await mod.engine.dispose()


@pytest.mark.asyncio
async def test_permission_grant_sod_conflict_and_pdp(tmp_path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'grants.db'}"
    mod = _load_service_module("permission-grant-service", db_url)
    from app.models import Base, RolePermissionsProjection, UserRoleGrantRecord
    from shared.idempotency import IdempotencyBase

    async with mod.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(IdempotencyBase.metadata.create_all)

    user_id = "11111111-1111-4111-8111-111111111111"
    role_assistant = "44444444-4444-4444-8444-444444444444"
    role_student = "55555555-5555-4555-8555-555555555555"

    async with mod.SessionLocal() as db:
        db.add(
            RolePermissionsProjection(
                role_id=role_assistant,
                role_code="COURSE_ASSISTANT",
                permissions=["lms:assignments:grade"],
                incompatible_role_codes=["STUDENT"],
            )
        )
        db.add(
            RolePermissionsProjection(
                role_id=role_student,
                role_code="STUDENT",
                permissions=["lms:course:read"],
                incompatible_role_codes=["COURSE_ASSISTANT"],
            )
        )
        db.add(
            UserRoleGrantRecord(
                grant_id="77777777-7777-4777-8777-777777777777",
                source_request_id=None,
                user_id=user_id,
                role_id=role_student,
                role_code="STUDENT",
                resource_scope="lms:course:cs-402",
                status="ACTIVE",
                granted_at=datetime.now(timezone.utc),
                expires_at=datetime.now(timezone.utc) + timedelta(days=100),
            )
        )
        await db.commit()

    transport = httpx.ASGITransport(app=mod.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_sod = await client.post(
            "/internal/v1/grants",
            json={
                "sourceRequestId": str(uuid.uuid4()),
                "userId": user_id,
                "roleId": role_assistant,
                "roleCode": "COURSE_ASSISTANT",
                "resourceScope": "lms:course:cs-402",
                "durationDays": 90,
                "incompatibleRoleCodes": ["STUDENT"],
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert r_sod.status_code == 409
        assert r_sod.headers["content-type"].startswith("application/problem+json")
        assert mod.event_bus.published_events[-1][2]["eventType"] == "grant.provisioning.failed"

        r_ok = await client.post(
            "/internal/v1/grants",
            json={
                "sourceRequestId": str(uuid.uuid4()),
                "userId": user_id,
                "roleId": role_assistant,
                "roleCode": "COURSE_ASSISTANT",
                "resourceScope": "lms:course:cs-101",
                "durationDays": 90,
                "incompatibleRoleCodes": ["STUDENT"],
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert r_ok.status_code == 201
        grant_id = r_ok.json()["grantId"]
        assert mod.event_bus.published_events[-1][2]["eventType"] == "grant.provisioned"

        lms_headers = _make_auth_header("LMS_SERVICE", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        r_pdp = await client.post(
            "/api/v1/access-check",
            json={
                "userId": user_id,
                "resourceScope": "lms:course:cs-101",
                "permission": "lms:assignments:grade",
            },
            headers=lms_headers,
        )
        assert r_pdp.status_code == 200
        assert r_pdp.json()["allowed"] is True
        assert r_pdp.json()["matchedGrantId"] == grant_id

        r_del = await client.delete(f"/internal/v1/grants/{grant_id}")
        assert r_del.status_code == 204
        assert mod.event_bus.published_events[-1][2]["eventType"] == "grant.revoked"

        r_pdp_after = await client.post(
            "/api/v1/access-check",
            json={
                "userId": user_id,
                "resourceScope": "lms:course:cs-101",
                "permission": "lms:assignments:grade",
            },
            headers=lms_headers,
        )
        assert r_pdp_after.status_code == 200
        assert r_pdp_after.json()["allowed"] is False

    await mod.engine.dispose()
