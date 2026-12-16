# Демонстрационные сценарии (ЛР №4)

Все клиентские запросы выполняются строго через единую точку входа **Kong API Gateway** (`http://localhost:8000`). Микросервисы и внутренние пути `/internal/v1/...` закрыты от внешнего доступа и работают только во внутренней Docker-сети `edu-net`.

## Карта реальных взаимодействий и моков

| Взаимодействие | Тип реализации | Примечание |
|---|---|---|
| Клиент → Kong API Gateway → 5 микросервисов | **Реальный** | `kong:3.8` DB-less (`infra/kong/kong.yml`), проверка JWT, Rate Limiting, `X-Correlation-Id` |
| `access-request-service` → `identity-directory-service` (`GET /internal/v1/users/{id}/context`) | **Реальный** | Синхронный REST внутри кластера |
| `access-request-service` → `role-policy-service` (`GET /internal/v1/roles/{id}/validation`) | **Реальный** | Синхронный REST + кэш Redis DB 1 |
| `access-request-service` → `permission-grant-service` (`POST /internal/v1/grants`, `DELETE /internal/v1/grants/{id}`) | **Реальный** | Шаги Саги, проверка SoD, прогрев/инвалидация Redis DB 0 |
| `permission-grant-service` → `role-policy-service` (`POST /internal/v1/policies/evaluate-auto`) | **Реальный** | Синхронный расчёт базовых ролей ABAC |
| Обмен событиями (`identity.events`, `policy.events`, `access-requests.events`, `grants.events`) | **Реальный** | `apache/kafka:3.8.0` в KRaft-режиме + Transactional Outbox в `access-request-service` |
| Хранилища (4 БД PostgreSQL, Redis, MongoDB) | **Реальный** | Паттерн Database per Service + Polyglot Persistence |
| Внешний SMTP / Push-шлюз ВУЗа | **Мок (WireMock)** | Контейнер `wiremock-smtp`, история запросов доступна на `http://localhost:8089/__admin/requests` |
| Keycloak (IdP) | **Заглушка (HS256 JWT)** | Секрет преднастроен в `kong.yml`, тестовые токены генерируются `scripts/generate_tokens.py` |
| 1С:Университет (Webhook приказов) | **Эмуляция** | Имитируется запросом `PATCH /api/v1/users/{userId}/status` с номером приказа `ПР-2026-1142` |

## Тестовые JWT-токены (HS256, валидны в Kong DB-less)

* `TOKEN_DEAN` (`DEAN_STAFF`): `eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6Ijk5OTk5OTk5LTk5OTktNDk5OS04OTk5LTk5OTk5OTk5OTk5OSIsInJvbGUiOiJERUFOX1NUQUZGIiwiZW1haWwiOiJ2LnBldHJvdkBlZHUtcG9ydGFsLnJ1IiwibmFtZSI6Ilx1MDQxZlx1MDQzNVx1MDQ0Mlx1MDQ0MFx1MDQzZVx1MDQzMiBcdTA0MTJcdTA0MzhcdTA0M2FcdTA0NDJcdTA0M2VcdTA0NDAgXHUwNDE4XHUwNDMyXHUwNDMwXHUwNDNkXHUwNDNlXHUwNDMyXHUwNDM4XHUwNDQ3IiwiaWF0IjoxNzY0MDAwMDAwLCJleHAiOjE5MjQ5MDU2MDB9.JUhHtAsGVp_M6mdZPh7MHPCiRFWFMZ_fHSawtSwLL0E`
* `TOKEN_ADMIN` (`SYSTEM_ADMIN`): `eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6ImFhYWFhYWFhLWFhYWEtNGFhYS04YWFhLWFhYWFhYWFhYWFhYSIsInJvbGUiOiJTWVNURU1fQURNSU4iLCJlbWFpbCI6ImFkbWluQGVkdS1wb3J0YWwucnUiLCJuYW1lIjoiXHUwNDIxXHUwNDNjXHUwNDM4XHUwNDQwXHUwNDNkXHUwNDNlXHUwNDMyIFx1MDQxMFx1MDQzYlx1MDQzNVx1MDQzYVx1MDQ0MVx1MDQzNVx1MDQzOSBcdTA0MWVcdTA0M2JcdTA0MzVcdTA0MzNcdTA0M2VcdTA0MzJcdTA0MzhcdTA0NDciLCJpYXQiOjE3NjQwMDAwMDAsImV4cCI6MTkyNDkwNTYwMH0.eahTdpv_CjwqKly14X6dcjE9EvGtRaNl3iht06CFg_E`
* `TOKEN_STUDENT` (`STUDENT`): `eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6IjExMTExMTExLTExMTEtNDExMS04MTExLTExMTExMTExMTExMSIsInJvbGUiOiJTVFVERU5UIiwiZW1haWwiOiJhLnNva29sb3ZAZWR1LXBvcnRhbC5ydSIsIm5hbWUiOiJcdTA0MjFcdTA0M2VcdTA0M2FcdTA0M2VcdTA0M2JcdTA0M2VcdTA0MzIgXHUwNDEwXHUwNDQwXHUwNDQyXHUwNDUxXHUwNDNjIFx1MDQxMFx1MDQzZFx1MDQzNFx1MDQ0MFx1MDQzNVx1MDQzNVx1MDQzMlx1MDQzOFx1MDQ0NyIsImlhdCI6MTc2NDAwMDAwMCwiZXhwIjoxOTI0OTA1NjAwfQ.pfoe6amgN7q70H-ksTA_owD0ay_tAq4iX8KbivhYMgQ`
* `TOKEN_LMS` (`LMS_SERVICE`): `eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJlZHUtcG9ydGFsLWtleSIsInN1YiI6ImJiYmJiYmJiLWJiYmItNGJiYi04YmJiLWJiYmJiYmJiYmJiYiIsInJvbGUiOiJMTVNfU0VSVklDRSIsImVtYWlsIjoibG1zLXN2Y0BlZHUtcG9ydGFsLnJ1IiwibmFtZSI6IkxNUyBQb3J0YWwgTW9kdWxlIiwiaWF0IjoxNzY0MDAwMDAwLCJleHAiOjE5MjQ5MDU2MDB9.pP49KM8sIfBdgKrh6R8KC6OANTbDri4KY1dlBvZGtFM`

## Сценарий 1. Успешный сквозной сценарий Саги (`sequence-success.png`)

1. `POST /api/v1/access-requests` на `COURSE_ASSISTANT` для Соколова (`11111111-1111-4111-8111-111111111111`) на курс `lms:course:cs-101` → `201 Created` (`PENDING_APPROVAL`).
2. Повтор с тем же `Idempotency-Key` и тем же телом → кэшированный `201` с тем же `requestId`; с другим телом → `409 Conflict` (`ProblemDetail`).
3. `POST /api/v1/access-requests/{requestId}/approve` → `202 Accepted` (`PROVISIONING`) → запуск Саги → `identity-directory` + `role-policy` + `permission-grant` (прогрев Redis + `grant.provisioned`) → `APPROVED_AND_ACTIVE` + `access.request.approved` через Outbox.
4. `POST /api/v1/access-check` → `200 OK` `{"allowed": true, "evaluatedFromCache": true}`.

## Сценарий 2. Сбой по SoD и компенсирующий откат Саги (`sequence-failure.png`)

1. `POST /api/v1/access-requests` на `COURSE_ASSISTANT` для Соколова на курс `lms:course:cs-402` (у него уже есть активный грант `STUDENT` на `cs-402`) → `201 Created`.
2. `POST /api/v1/access-requests/{requestId}/approve` → `202 Accepted` → `permission-grant-service` обнаруживает конфликт SoD → `409 Conflict` + `grant.provisioning.failed` (грант не создаётся, Redis чист).
3. Оркестратор откатывает заявку в `PROVISIONING_FAILED` (`SOD_CONFLICT`) и через Outbox публикует `access.request.failed`.
4. `GET /api/v1/audit-logs?correlationId=...` содержит записи инцидента в MongoDB, а `GET http://localhost:8089/__admin/requests` подтверждает доставку уведомления в WireMock.

## Сценарий 3. Каскадный отзыв прав при отчислении (`user.expelled`)

1. `PATCH /api/v1/users/11111111-1111-4111-8111-111111111111/status` → `EXPELLED` (`orderNumber: ПР-2026-1142`) → публикация `user.expelled` в `identity.events`.
2. `permission-grant-service` отзывает все активные гранты и чистит Redis (`POST /api/v1/access-check` → `allowed: false`).
3. `access-request-service` автоматически переводит висящие заявки в `CANCELLED_USER_EXPELLED`.

## Автоматический прогон

```bash
python scripts/run_e2e_demo.py
```
