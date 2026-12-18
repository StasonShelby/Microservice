# Автоматизированная система управления правами пользователей образовательного портала (ЛР №4)

Реализация микросервисной архитектуры, спроектированной в лабораторной работе №3. Основной акцент — соответствие OpenAPI 3.1.0 / AsyncAPI 2.6.0 контрактам, оркестрируемая распределённая Сага с компенсацией по матрице SoD, паттерн Transactional Outbox, кэширование PDP в Redis, идемпотентность (`Idempotency-Key`), единая модель ошибок RFC 9457 (`ProblemDetail`) и сквозная трассировка (`X-Correlation-Id`).

## 1. Стек технологий

* **Python 3.12 + FastAPI + Pydantic v2** — нативная поддержка OpenAPI 3.1.0, асинхронный стек (`httpx`, `SQLAlchemy 2 + asyncpg`, `redis.asyncio`, `motor`, `aiokafka`).
* **Kong 3.8 DB-less (`infra/kong/kong.yml`)** — единая точка входа (`localhost:8000`), проверка HS256 JWT, Rate Limiting (200 req/min), генерация/проброс `X-Correlation-Id`, блокировка `/internal/v1/...`.
* **Хранилища (Database per Service + Polyglot Persistence):** PostgreSQL 16 (`identity_db`, `policy_db`, `requests_db`, `grants_db`), Redis 7 (PDP и политики), MongoDB 7 (`audit_notifications_db`).
* **Брокер событий:** Apache Kafka 3.8.0 (KRaft) с 4 топиками (`identity.events`, `policy.events`, `access-requests.events`, `grants.events`).

## 2. Реализованные сервисы и карта «Реальный сервис vs Мок»

Реализованы **все 5 бизнес-микросервисов**:
1. `identity-directory-service` (`identity_db`)
2. `role-policy-service` (`policy_db` + Redis DB 1)
3. `access-request-service` (`requests_db` + Transactional Outbox)
4. `permission-grant-service` (`grants_db` + Redis DB 0)
5. `audit-notification-service` (`MongoDB audit_notifications_db`)

* **Реальные взаимодействия:** Kong API Gateway, все 5 сервисов, все 4 синхронных внутренних REST-вызова, все 4 топика Apache Kafka, PostgreSQL, Redis, MongoDB.
* **Моки и заглушки:**
  * Внешний **SMTP / Push-шлюз ВУЗа** → **WireMock** (`mocks/wiremock/mappings/`, просмотр на `http://localhost:8089/__admin/requests`);
  * **Keycloak (IdP)** → HS256 JWT-конфигурация в Kong DB-less (`scripts/generate_tokens.py`);
  * **1С:Университет** → эмулируется вызовом `PATCH /api/v1/users/{userId}/status`.

## 3. Запуск и проверка

```bash
# 1. Сборка и запуск всего стенда
docker compose up -d --build

# 2. Проверка статуса контейнеров
docker compose ps

# 3. Автоматический E2E-прогон всех сценариев через Kong (http://localhost:8000)
python scripts/run_e2e_demo.py

# 4. Сброс БД к начальным seed-данным
docker compose down -v && docker compose up -d
```

Для ручной демонстрации импортируйте `postman/edu-access-platform.postman_collection.json` и сверяйтесь с `docs/demo-scenarios.md`.

## 4. Автотесты

```bash
# Unit-тесты бизнес-логики (без внешних зависимостей)
PYTHONPATH=services python -m unittest discover -s services/tests -p "test_domain_unit.py" -v

# Полный набор unit + интеграционных тестов (FastAPI + SQLite + ASGI)
pip install -r requirements-dev.txt
pytest -v
```
## CI/CD пайплайн (Лабораторная работа №5)

[![Edu Access Platform CI/CD](https://github.com/StasonShelby/Microservice/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/StasonShelby/Microservice/actions/workflows/ci-cd.yml)

* **Платформа:** GitHub Actions + GitHub Container Registry (`ghcr.io`)
* **Ссылка на работающий пайплайн:** [GitHub Actions — Edu Access Platform CI/CD](https://github.com/StasonShelby/Microservice/actions/workflows/ci-cd.yml)
* **Подробная документация и скриншоты прогонов:** [`docs/cicd.md`](docs/cicd.md)

### Что делает пайплайн на каждом этапе

1. **`lint-contracts`** — валидирует все OpenAPI 3.x и AsyncAPI спецификации (`api/*.yaml`), декларативную конфигурацию Kong (`infra/kong/kong.yml`) и `docker-compose.yml`.
2. **`build-services` (матрица по всем 5 микросервисам)** — устанавливает зависимости Python с кэшированием `pip` и проверяет сборку/компиляцию исходного кода каждого сервиса.
3. **`unit-tests`** — запускает доменные unit-тесты (`services/tests/test_domain_unit.py`: SoD, ABAC, Сага, идемпотентность, JWT) и аудит зависимостей (`pip-audit`). При падении хотя бы одного теста сборка и публикация образов блокируются.
4. **`package-and-publish` (CD, матрица по всем 5 микросервисам)** — собирает Docker-образы через Buildx с кэшированием слоёв (`type=gha`) и при `push` в `main` публикует их в `ghcr.io/stasonshelby/microservice/<service>` с использованием защищённого `GITHUB_TOKEN`.
5. **`deploy-staging-e2e` (CD Staging)** — разворачивает полный стенд в Docker Compose прямо на раннере и прогоняет сквозные E2E-сценарии (`scripts/run_e2e_demo.py`).

### Как проверить работу пайплайна

* **В GitHub:** откройте вкладку **Actions → Edu Access Platform CI/CD** (можно запустить вручную кнопкой **Run workflow** или сделать `push` / создать Pull Request в `main`).
* **Локально:**
  ```bash
  # 1. Валидация Docker Compose и компиляция кода
  docker compose config -q
  python -m compileall -q services/shared services/*/app

  # 2. Запуск unit-тестов (Windows PowerShell)
  $env:PYTHONPATH="services"
  python -m unittest discover -s services/tests -p "test_domain_unit.py" -v

  # 3. Развёртывание стенда и E2E-прогон
  docker compose down -v
  docker compose up -d --build
  python scripts/run_e2e_demo.py
  ```
## CI/CD пайплайн (Лабораторная работа №5)

[![Edu Access Platform CI/CD](https://github.com/StasonShelby/Microservice/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/StasonShelby/Microservice/actions/workflows/ci-cd.yml)

* **Платформа:** GitHub Actions + GitHub Container Registry (`ghcr.io`)
* **Ссылка на работающий пайплайн:** [GitHub Actions — Edu Access Platform CI/CD](https://github.com/StasonShelby/Microservice/actions/workflows/ci-cd.yml)
* **Подробная документация и скриншоты прогонов:** [`docs/cicd.md`](docs/cicd.md)

### Что делает пайплайн на каждом этапе

1. **`lint-contracts`** — валидирует все OpenAPI 3.x и AsyncAPI спецификации (`api/*.yaml`), декларативную конфигурацию Kong (`infra/kong/kong.yml`) и `docker-compose.yml`.
2. **`build-services` (матрица по всем 5 микросервисам)** — устанавливает зависимости Python с кэшированием `pip` и проверяет сборку/компиляцию исходного кода каждого сервиса.
3. **`unit-tests`** — запускает доменные unit-тесты (`services/tests/test_domain_unit.py`: SoD, ABAC, Сага, идемпотентность, JWT) и аудит зависимостей (`pip-audit`). При падении хотя бы одного теста сборка и публикация образов блокируются.
4. **`package-and-publish` (CD, матрица по всем 5 микросервисам)** — собирает Docker-образы через Buildx с кэшированием слоёв (`type=gha`) и при `push` в `main` публикует их в `ghcr.io/stasonshelby/microservice/<service>` с использованием защищённого `GITHUB_TOKEN`.
5. **`deploy-staging-e2e` (CD Staging)** — разворачивает полный стенд в Docker Compose прямо на раннере и прогоняет сквозные E2E-сценарии (`scripts/run_e2e_demo.py`).

### Как проверить работу пайплайна

* **В GitHub:** откройте вкладку **Actions → Edu Access Platform CI/CD** (можно запустить вручную кнопкой **Run workflow** или сделать `push` / создать Pull Request в `main`).
* **Локально:**
  ```bash
  # 1. Валидация Docker Compose и компиляция кода
  docker compose config -q
  python -m compileall -q services/shared services/*/app

  # 2. Запуск unit-тестов (Windows PowerShell)
  $env:PYTHONPATH="services"
  python -m unittest discover -s services/tests -p "test_domain_unit.py" -v

  # 3. Развёртывание стенда и E2E-прогон
  docker compose down -v
  docker compose up -d --build
  python scripts/run_e2e_demo.py
  ```
