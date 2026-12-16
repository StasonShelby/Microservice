#!/usr/bin/env python3
import json
import time
import urllib.error
import urllib.request
import uuid

BASE_URL = "http://localhost:8000"
WIREMOCK_URL = "http://localhost:8089"

TOKEN_STUDENT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6IjExMTExMTExLTExMTEtNDExMS04MTExLTExMTExMTExMTExMSIsInJvbGUiOiJTVFVERU5UIiwiZW1haWwiOiJhLnNva29sb3ZAZWR1LXBvcnRhbC5ydSIsIm5hbWUiOiJcdTA0MjFcdTA0M2VcdTA0M2FcdTA0M2VcdTA0M2JcdTA0M2VcdTA0MzIgXHUwNDEwXHUwNDQwXHUwNDQyXHUwNDUxXHUwNDNjIFx1MDQxMFx1MDQzZFx1MDQzNFx1MDQ0MFx1MDQzNVx1MDQzNVx1MDQzMlx1MDQzOFx1MDQ0NyIsImlhdCI6MTc2NDAwMDAwMCwiZXhwIjoxOTI0OTA1NjAwfQ.pfoe6amgN7q70H-ksTA_owD0ay_tAq4iX8KbivhYMgQ"
TOKEN_DEAN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6Ijk5OTk5OTk5LTk5OTktNDk5OS04OTk5LTk5OTk5OTk5OTk5OSIsInJvbGUiOiJERUFOX1NUQUZGIiwiZW1haWwiOiJ2LnBldHJvdkBlZHUtcG9ydGFsLnJ1IiwibmFtZSI6Ilx1MDQxZlx1MDQzNVx1MDQ0Mlx1MDQ0MFx1MDQzZVx1MDQzMiBcdTA0MTJcdTA0MzhcdTA0M2FcdTA0NDJcdTA0M2VcdTA0NDAgXHUwNDE4XHUwNDMyXHUwNDMwXHUwNDNkXHUwNDNlXHUwNDMyXHUwNDM4XHUwNDQ3IiwiaWF0IjoxNzY0MDAwMDAwLCJleHAiOjE5MjQ5MDU2MDB9.JUhHtAsGVp_M6mdZPh7MHPCiRFWFMZ_fHSawtSwLL0E"
TOKEN_ADMIN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6ImFhYWFhYWFhLWFhYWEtNGFhYS04YWFhLWFhYWFhYWFhYWFhYSIsInJvbGUiOiJTWVNURU1fQURNSU4iLCJlbWFpbCI6ImFkbWluQGVkdS1wb3J0YWwucnUiLCJuYW1lIjoiXHUwNDIxXHUwNDNjXHUwNDM4XHUwNDQwXHUwNDNkXHUwNDNlXHUwNDMyIFx1MDQxMFx1MDQzYlx1MDQzNVx1MDQzYVx1MDQ0MVx1MDQzNVx1MDQzOSBcdTA0MWVcdTA0M2JcdTA0MzVcdTA0MzNcdTA0M2VcdTA0MzJcdTA0MzhcdTA0NDciLCJpYXQiOjE3NjQwMDAwMDAsImV4cCI6MTkyNDkwNTYwMH0.eahTdpv_CjwqKly14X6dcjE9EvGtRaNl3iht06CFg_E"
TOKEN_LMS = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6ImJiYmJiYmJiLWJiYmItNGJiYi04YmJiLWJiYmJiYmJiYmJiYiIsInJvbGUiOiJMTVNfU0VSVklDRSIsImVtYWlsIjoibG1zLXN2Y0BlZHUtcG9ydGFsLnJ1IiwibmFtZSI6IkxNUyBQb3J0YWwgTW9kdWxlIiwiaWF0IjoxNzY0MDAwMDAwLCJleHAiOjE5MjQ5MDU2MDB9.pP49KM8sIfBdgKrh6R8KC6OANTbDri4KY1dlBvZGtFM"

USER_SOKOLOV = "11111111-1111-4111-8111-111111111111"
ROLE_ASSISTANT = "44444444-4444-4444-8444-444444444444"


def api_call(method: str, path: str, token: str = "", body=None, headers=None, base_url: str = BASE_URL):
    req_headers = {"Accept": "application/json"}
    if token:
        req_headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None), dict(resp.headers)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            parsed = json.loads(raw) if raw else None
        except Exception:
            parsed = raw
        return err.code, parsed, dict(err.headers)


def step(title: str):
    print(f"\n========================================================================\n>>> {title}\n========================================================================")


def main():
    step("0. Проверка Kong API Gateway: запрос без JWT -> 401")
    code, body, _ = api_call("GET", "/api/v1/users")
    print(f"HTTP {code}: {body}")
    assert code == 401, f"Ожидался 401, получен {code}"

    step("1. HAPPY PATH: Создание заявки COURSE_ASSISTANT на курс lms:course:cs-101")
    corr_happy = str(uuid.uuid4())
    idem_create = str(uuid.uuid4())
    create_payload = {
        "targetUserId": USER_SOKOLOV,
        "roleId": ROLE_ASSISTANT,
        "resourceScope": "lms:course:cs-101",
        "durationDays": 90,
        "justification": "Назначение ассистентом преподавателя для проверки лабораторных по курсу CS-101",
    }
    code, req_obj, hdrs = api_call(
        "POST",
        "/api/v1/access-requests",
        token=TOKEN_DEAN,
        body=create_payload,
        headers={"Idempotency-Key": idem_create, "X-Correlation-Id": corr_happy},
    )
    print(f"HTTP {code} | X-Correlation-Id={hdrs.get('X-Correlation-Id')} | {req_obj}")
    assert code == 201 and req_obj["status"] == "PENDING_APPROVAL"
    req_happy_id = req_obj["requestId"]

    step("1b. Проверка Idempotency-Key (повтор -> 201 тот же ID; другое тело -> 409 ProblemDetail)")
    code_dup, req_dup, _ = api_call(
        "POST",
        "/api/v1/access-requests",
        token=TOKEN_DEAN,
        body=create_payload,
        headers={"Idempotency-Key": idem_create},
    )
    assert code_dup == 201 and req_dup["requestId"] == req_happy_id
    code_conflict, err_body, _ = api_call(
        "POST",
        "/api/v1/access-requests",
        token=TOKEN_DEAN,
        body=dict(create_payload, durationDays=30),
        headers={"Idempotency-Key": idem_create},
    )
    print(f"Повтор с другим телом -> HTTP {code_conflict}: {err_body}")
    assert code_conflict == 409

    step("1c. Согласование заявки Завкафедрой (202 Accepted -> Сага -> APPROVED_AND_ACTIVE)")
    code, approved, _ = api_call(
        "POST",
        f"/api/v1/access-requests/{req_happy_id}/approve",
        token=TOKEN_DEAN,
        body={"comment": "Согласовано заведующим кафедрой на осенний семестр"},
        headers={"Idempotency-Key": str(uuid.uuid4()), "X-Correlation-Id": corr_happy},
    )
    assert code == 202

    final_req = None
    for _ in range(15):
        time.sleep(0.5)
        _, final_req, _ = api_call("GET", f"/api/v1/access-requests/{req_happy_id}", token=TOKEN_DEAN)
        if final_req and final_req["status"] == "APPROVED_AND_ACTIVE":
            break
    print(f"Итог Саги: {final_req}")
    assert final_req["status"] == "APPROVED_AND_ACTIVE"

    step("1d. Проверка PDP (/api/v1/access-check) — allowed=true, evaluatedFromCache=true")
    code, pdp, _ = api_call(
        "POST",
        "/api/v1/access-check",
        token=TOKEN_LMS,
        body={
            "userId": USER_SOKOLOV,
            "resourceScope": "lms:course:cs-101",
            "permission": "lms:assignments:grade",
        },
    )
    print(f"PDP ответ -> HTTP {code}: {pdp}")
    assert code == 200 and pdp["allowed"] is True and pdp["evaluatedFromCache"] is True

    step("2. FAILURE + COMPENSATION: Заявка COURSE_ASSISTANT на cs-402 (конфликт SoD с STUDENT)")
    corr_fail = str(uuid.uuid4())
    code, req_fail, _ = api_call(
        "POST",
        "/api/v1/access-requests",
        token=TOKEN_DEAN,
        body={
            "targetUserId": USER_SOKOLOV,
            "roleId": ROLE_ASSISTANT,
            "resourceScope": "lms:course:cs-402",
            "durationDays": 60,
            "justification": "Попытка назначить студента ассистентом на курс, который он сам изучает",
        },
        headers={"Idempotency-Key": str(uuid.uuid4()), "X-Correlation-Id": corr_fail},
    )
    assert code == 201
    req_fail_id = req_fail["requestId"]

    code, _, _ = api_call(
        "POST",
        f"/api/v1/access-requests/{req_fail_id}/approve",
        token=TOKEN_DEAN,
        body={"comment": "Пробное согласование для демонстрации SoD"},
        headers={"Idempotency-Key": str(uuid.uuid4()), "X-Correlation-Id": corr_fail},
    )
    assert code == 202

    failed_req = None
    for _ in range(15):
        time.sleep(0.5)
        _, failed_req, _ = api_call("GET", f"/api/v1/access-requests/{req_fail_id}", token=TOKEN_DEAN)
        if failed_req and failed_req["status"] == "PROVISIONING_FAILED":
            break
    print(f"Итог компенсации: {failed_req}")
    assert failed_req["status"] == "PROVISIONING_FAILED"
    assert "SOD_CONFLICT" in (failed_req.get("failureReason") or "")

    step("3. Проверка журнала аудита ИБ (MongoDB) и WireMock SMTP-шлюза")
    time.sleep(2)
    code, audit_fail, _ = api_call(
        "GET", f"/api/v1/audit-logs?correlationId={corr_fail}", token=TOKEN_ADMIN
    )
    print(json.dumps(audit_fail, indent=2, ensure_ascii=False))
    assert code == 200 and audit_fail["meta"]["totalElements"] >= 1

    code, notifs, _ = api_call(
        "GET", f"/api/v1/notifications?recipientUserId={USER_SOKOLOV}", token=TOKEN_STUDENT
    )
    print(f"Уведомлений студента: {notifs['meta']['totalElements']}")
    assert code == 200 and notifs["meta"]["totalElements"] >= 1

    _, wm_reqs, _ = api_call("GET", "/__admin/requests", base_url=WIREMOCK_URL)
    print(f"WireMock SMTP/Push-шлюз принял запросов: {len(wm_reqs.get('requests', []))}")

    step("4. КАСКАДНЫЙ ОТЗЫВ ПРИ ОТЧИСЛЕНИИ: PATCH status -> EXPELLED")
    _, pending_req, _ = api_call(
        "POST",
        "/api/v1/access-requests",
        token=TOKEN_DEAN,
        body={
            "targetUserId": USER_SOKOLOV,
            "roleId": ROLE_ASSISTANT,
            "resourceScope": "lms:course:cs-205",
            "durationDays": 45,
            "justification": "Заявка, которая должна автоматически отмениться при отчислении студента",
        },
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    pending_id = pending_req["requestId"]

    code, expelled_profile, _ = api_call(
        "PATCH",
        f"/api/v1/users/{USER_SOKOLOV}/status",
        token=TOKEN_DEAN,
        body={
            "status": "EXPELLED",
            "orderNumber": "ПР-2026-1142",
            "reason": "Отчисление по собственному желанию",
        },
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert code == 200 and expelled_profile["status"] == "EXPELLED"

    time.sleep(2.5)
    _, pdp_after, _ = api_call(
        "POST",
        "/api/v1/access-check",
        token=TOKEN_LMS,
        body={
            "userId": USER_SOKOLOV,
            "resourceScope": "lms:course:cs-101",
            "permission": "lms:assignments:grade",
        },
    )
    print(f"PDP после отчисления: {pdp_after}")
    assert pdp_after["allowed"] is False

    _, cancelled_req, _ = api_call("GET", f"/api/v1/access-requests/{pending_id}", token=TOKEN_DEAN)
    print(f"Висящая заявка после отчисления: {cancelled_req['status']}")
    assert cancelled_req["status"] == "CANCELLED_USER_EXPELLED"

    print("\nВСЕ E2E-СЦЕНАРИИ УСПЕШНО ПРОЙДЕНЫ!")


if __name__ == "__main__":
    main()
