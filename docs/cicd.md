# CI/CD пайплайн платформы Edu Access Platform (ЛР №5)

Документ описывает архитектуру, настройку и эксплуатацию конвейера непрерывной интеграции и доставки (CI/CD) для микросервисной системы управления правами доступа (`Edu Access Platform`).

---

## 1. Выбор платформы CI/CD и обоснование

В качестве платформы CI/CD выбран **GitHub Actions**.

**Обоснование выбора:**
1. **Нативная интеграция с репозиторием:** исходный код проекта уже размещён в GitHub (`StasonShelby/Microservice`), поэтому пайплайн настраивается декларативно в файле `.github/workflows/ci-cd.yml` без развёртывания и администрирования отдельного CI-сервера (в отличие от Jenkins или TeamCity).
2. **Встроенный реестр контейнеров (GHCR):** GitHub Container Registry (`ghcr.io`) доступен «из коробки» и поддерживает авторизацию через эфемерный токен `GITHUB_TOKEN`, что исключает хранение статических паролей и ключей в коде.
3. **Матричные сборки (`strategy.matrix`):** позволяют описать сборку и упаковку всех 5 микросервисов одним переиспользуемым шаблоном и выполнять их параллельно.
4. **Встроенное кэширование:** поддержка кэширования зависимостей `pip` (`actions/setup-python`) и слоёв Docker Buildx (`type=gha`) существенно сокращает время повторных сборок.
5. **Поддержка Docker Compose на раннере:** образ `ubuntu-latest` содержит предустановленный Docker Engine и Compose v2, что позволяет автоматически разворачивать полноценное staging-окружение (Kong, 5 сервисов, PostgreSQL, MongoDB, Redis, Kafka, WireMock) и прогонять сквозные E2E-сценарии.

---

## 2. Архитектура и этапы пайплайна

Конфигурация расположена в `.github/workflows/ci-cd.yml`. Пайплайн автоматически запускается при:
* `push` в ветку `main` (полный цикл CI + публикация образов в GHCR + staging E2E);
* создании или обновлении `pull_request` в `main` (CI-проверки и тестовая сборка образов без публикации в реестр);
* ручном запуске (`workflow_dispatch`) через вкладку **Actions**.

### Граф этапов

```text
  [1. lint-contracts]        [2. build-services (matrix x5)]
           \                         /
            \                       /
             v                     v
              [3. unit-tests & audit]
                        |
                        v
        [4. package-and-publish (matrix x5)]  --> ghcr.io/stasonshelby/microservice/<service>
                        | (только push в main / workflow_dispatch)
                        v
         [5. deploy-staging-e2e]              --> docker compose up + run_e2e_demo.py
```

### Подробное описание этапов

| № | Job | Назначение | Что проверяется / публикуется |
|---|-----|------------|-------------------------------|
| 1 | `lint-contracts` | Валидация контрактов и инфраструктуры | Проверка синтаксиса и обязательных секций OpenAPI 3.x / AsyncAPI (`api/*.yaml`), декларативного конфига `infra/kong/kong.yml` и `docker compose config -q`. |
| 2 | `build-services` | Сборка всех 5 микросервисов (параллельная матрица) | Установка зависимостей `requirements.txt` с pip-кэшированием и компиляция Python-кода (`python -m compileall`) для `identity-directory-service`, `role-policy-service`, `access-request-service`, `permission-grant-service`, `audit-notification-service` и общего модуля `shared`. |
| 3 | `unit-tests` | Юнит-тестирование и аудит зависимостей | Запуск 8 доменных unit-тестов (`services/tests/test_domain_unit.py`: матрица SoD, ABAC, конечный автомат Саги, канонический хэш идемпотентности, JWT) и аудит пакетов через `pip-audit`. |
| 4 | `package-and-publish` | Сборка Docker-образов и CD-публикация в GHCR (матрица x5) | Сборка образов всех 5 сервисов через Docker Buildx с кэшированием слоёв (`type=gha`). При `push` в `main` образы публикуются в `ghcr.io/stasonshelby/microservice/<service>` с тегами `latest` и `sha-<commit>`. При `pull_request` выполняется только проверка сборки без отправки в реестр. |
| 5 | `deploy-staging-e2e` | Staging-развёртывание и сквозное E2E-тестирование | Поднятие всех 12 контейнеров стенда через `docker compose up -d --build`, ожидание статуса `healthy` и прогон `scripts/run_e2e_demo.py` (JWT 401 на Kong, Happy Path + Redis PDP, идемпотентность RFC 9457, компенсация SoD + MongoDB + WireMock, каскадный отзыв `user.expelled`). |

---

## 3. Безопасность, секреты и кэширование

* **Безопасное управление секретами:**
  * В репозитории не хранятся токены доступа к реестрам и приватные ключи.
  * Для публикации образов в `ghcr.io` используется автоматически генерируемый эфемерный токен `${{ secrets.GITHUB_TOKEN }}` с минимально необходимыми правами, явно ограниченными в заголовке workflow:
    ```yaml
    permissions:
      contents: read
      packages: write
    ```
  * При запуске из `pull_request` шаг логина и публикации (`push`) отключён условием `github.event_name != 'pull_request'`.
* **Кэширование для ускорения сборок:**
  * **Зависимости Python (`pip`):** кэшируются через встроенный механизм `actions/setup-python@v5` (`cache: "pip"`) с привязкой к хэшам `requirements.txt`.
  * **Слои Docker-образов:** кэшируются средствами GitHub Actions Cache (`cache-from: type=gha,scope=<service>` и `cache-to: type=gha,mode=max,scope=<service>`), что ускоряет пересборку контейнеров при изменениях только исходного кода приложения.

---

## 4. Настройка репозитория и локальная проверка

### Требования к настройкам GitHub
1. В настройках репозитория **Settings → Actions → General → Workflow permissions** должны быть разрешены права **Read and write permissions** (для публикации пакетов в GHCR).
2. После первого успешного `push` в `main` опубликованные образы появляются в разделе **Packages** репозитория (`ghcr.io/stasonshelby/microservice/<service>`).

### Локальный запуск аналогичных проверок

```bash
# 1. Проверка конфигурации Docker Compose
docker compose config -q

# 2. Проверка компиляции Python-кода всех сервисов
python -m compileall -q services/shared services/*/app

# 3. Запуск доменных unit-тестов (8/8)
PYTHONPATH=services python -m unittest discover -s services/tests -p "test_domain_unit.py" -v

# 4. Поднятие staging-стенда и прогон сквозных E2E-сценариев
docker compose down -v
docker compose up -d --build
python scripts/run_e2e_demo.py
```

---

## 5. Демонстрация работы пайплайна

### 5.1. Успешный прогон пайплайна (push в `main`)

Все 5 этапов (`lint-contracts`, `build-services` x5, `unit-tests`, `package-and-publish` x5, `deploy-staging-e2e`) завершились со статусом **Success**:
* Все 8 доменных unit-тестов пройдены (`OK`).
* Все 5 Docker-образов собраны и опубликованы в GitHub Container Registry (`ghcr.io`).
* Staging-окружение поднято на раннере, скрипт `run_e2e_demo.py` подтвердил прохождение всех бизнес-сценариев (`ВСЕ E2E-СЦЕНАРИИ УСПЕШНО ПРОЙДЕНЫ!`).

![Успешный прогон CI/CD пайплайна](cicd-success.png)

![Опубликованные образы в GHCR](cicd-packages.png)

### 5.2. Неуспешный прогон (обработка падения unit-теста в Pull Request)

Для проверки защитного механизма CI была создана тестовая ветка с намеренно нарушенной проверкой правила матрицы SoD в `services/tests/test_domain_unit.py` и открыт Pull Request в `main`.

**Поведение пайплайна:**
1. Этапы `lint-contracts` и `build-services` прошли успешно (синтаксис и контракты корректны).
2. Этап `unit-tests` завершился со статусом **Failure** с подробным отчётом об упавшем `AssertionError`.
3. Последующие CD-этапы (`package-and-publish` и `deploy-staging-e2e`) были автоматически **пропущены (`Skipped`)** благодаря зависимости `needs: [ unit-tests ]`, не допустив сборки и публикации дефектного образа в реестр.

![Неуспешный прогон CI при падении теста](cicd-failure.png)
