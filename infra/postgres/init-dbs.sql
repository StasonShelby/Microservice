-- Паттерн Database per Service: 4 изолированные БД внутри PostgreSQL
CREATE DATABASE identity_db;
CREATE DATABASE policy_db;
CREATE DATABASE requests_db;
CREATE DATABASE grants_db;

-- =========================================================================
-- 1. identity_db (identity-directory-service)
-- =========================================================================
\connect identity_db

CREATE TABLE IF NOT EXISTS users (
    user_id UUID PRIMARY KEY,
    full_name VARCHAR(200) NOT NULL,
    email VARCHAR(200) UNIQUE NOT NULL,
    category VARCHAR(32) NOT NULL,
    status VARCHAR(32) NOT NULL,
    org_unit_id UUID NOT NULL,
    org_unit_name VARCHAR(255),
    department_code VARCHAR(64),
    course_year INTEGER,
    group_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    group_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_order_number VARCHAR(64),
    last_status_reason VARCHAR(500),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key UUID PRIMARY KEY,
    endpoint VARCHAR(255) NOT NULL,
    payload_hash VARCHAR(64) NOT NULL,
    status_code INTEGER NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO users (
    user_id, full_name, email, category, status,
    org_unit_id, org_unit_name, department_code, course_year, group_ids, group_codes
) VALUES
(
    '11111111-1111-4111-8111-111111111111',
    'Соколов Артём Андреевич',
    'a.sokolov@edu-portal.ru',
    'STUDENT',
    'ACTIVE',
    '22222222-2222-4222-8222-222222222222',
    'Институт компьютерных технологий и информационной безопасности',
    'MOPEVM',
    4,
    '["33333333-3333-4333-8333-333333333333"]'::jsonb,
    '["КТбо4-8"]'::jsonb
),
(
    '11111111-1111-4111-8111-222222222222',
    'Иванова Мария Сергеевна',
    'm.ivanova@edu-portal.ru',
    'STUDENT',
    'ACTIVE',
    '22222222-2222-4222-8222-222222222222',
    'Институт компьютерных технологий и информационной безопасности',
    'MOPEVM',
    2,
    '["33333333-3333-4333-8333-444444444444"]'::jsonb,
    '["КТбо2-4"]'::jsonb
),
(
    '99999999-9999-4999-8999-999999999999',
    'Петров Виктор Иванович',
    'v.petrov@edu-portal.ru',
    'DEAN_STAFF',
    'ACTIVE',
    '22222222-2222-4222-8222-222222222222',
    'Институт компьютерных технологий и информационной безопасности',
    'MOPEVM',
    NULL,
    '[]'::jsonb,
    '[]'::jsonb
),
(
    'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
    'Смирнов Алексей Олегович',
    'admin@edu-portal.ru',
    'SYSTEM_ADMIN',
    'ACTIVE',
    '22222222-2222-4222-8222-222222222222',
    'Центр информационных технологий ВУЗа',
    'CIT',
    NULL,
    '[]'::jsonb,
    '[]'::jsonb
)
ON CONFLICT (user_id) DO NOTHING;

-- =========================================================================
-- 2. policy_db (role-policy-service)
-- =========================================================================
\connect policy_db

CREATE TABLE IF NOT EXISTS roles (
    role_id UUID PRIMARY KEY,
    code VARCHAR(64) UNIQUE NOT NULL,
    name VARCHAR(150) NOT NULL,
    requires_approval BOOLEAN NOT NULL DEFAULT TRUE,
    approver_role VARCHAR(64),
    max_duration_days INTEGER,
    permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
    incompatible_role_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
    allowed_categories JSONB NOT NULL DEFAULT '["STUDENT","TEACHER","METHODIST","DEAN_STAFF","SYSTEM_ADMIN"]'::jsonb,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key UUID PRIMARY KEY,
    endpoint VARCHAR(255) NOT NULL,
    payload_hash VARCHAR(64) NOT NULL,
    status_code INTEGER NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO roles (
    role_id, code, name, requires_approval, approver_role, max_duration_days,
    permissions, incompatible_role_codes, allowed_categories, active
) VALUES
(
    '44444444-4444-4444-8444-444444444444',
    'COURSE_ASSISTANT',
    'Ассистент преподавателя курса',
    TRUE,
    'DEAN_STAFF',
    180,
    '["lms:assignments:grade", "lms:materials:edit", "lms:course:read"]'::jsonb,
    '["STUDENT"]'::jsonb,
    '["STUDENT", "TEACHER", "METHODIST"]'::jsonb,
    TRUE
),
(
    '55555555-5555-4555-8555-555555555555',
    'STUDENT',
    'Обучающийся курса',
    FALSE,
    NULL,
    1825,
    '["lms:course:read", "lms:assignments:submit"]'::jsonb,
    '["COURSE_ASSISTANT", "DEAN_GRADE_AUDITOR"]'::jsonb,
    '["STUDENT"]'::jsonb,
    TRUE
),
(
    '66666666-6666-4666-8666-666666666666',
    'DEAN_GRADE_AUDITOR',
    'Аудитор экзаменационных ведомостей деканата',
    TRUE,
    'SYSTEM_ADMIN',
    30,
    '["grades:sheets:read", "grades:audit:export"]'::jsonb,
    '["STUDENT"]'::jsonb,
    '["DEAN_STAFF", "METHODIST", "SYSTEM_ADMIN"]'::jsonb,
    TRUE
)
ON CONFLICT (role_id) DO NOTHING;

-- =========================================================================
-- 3. requests_db (access-request-service + Transactional Outbox)
-- =========================================================================
\connect requests_db

CREATE TABLE IF NOT EXISTS access_requests (
    request_id UUID PRIMARY KEY,
    target_user_id UUID NOT NULL,
    role_id UUID NOT NULL,
    resource_scope VARCHAR(255) NOT NULL,
    duration_days INTEGER NOT NULL,
    justification VARCHAR(1000) NOT NULL,
    status VARCHAR(64) NOT NULL,
    decision_comment VARCHAR(500),
    failure_reason TEXT,
    correlation_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS outbox_events (
    event_id UUID PRIMARY KEY,
    topic VARCHAR(128) NOT NULL,
    partition_key VARCHAR(128) NOT NULL,
    event_type VARCHAR(128) NOT NULL,
    envelope JSONB NOT NULL,
    published BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    published_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS processed_events (
    event_id UUID PRIMARY KEY,
    event_type VARCHAR(128) NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key UUID PRIMARY KEY,
    endpoint VARCHAR(255) NOT NULL,
    payload_hash VARCHAR(64) NOT NULL,
    status_code INTEGER NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- =========================================================================
-- 4. grants_db (permission-grant-service)
-- =========================================================================
\connect grants_db

CREATE TABLE IF NOT EXISTS user_role_grants (
    grant_id UUID PRIMARY KEY,
    source_request_id UUID,
    user_id UUID NOT NULL,
    role_id UUID NOT NULL,
    role_code VARCHAR(64) NOT NULL,
    resource_scope VARCHAR(255) NOT NULL,
    status VARCHAR(32) NOT NULL,
    granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS role_permissions_projection (
    role_id UUID PRIMARY KEY,
    role_code VARCHAR(64) UNIQUE NOT NULL,
    permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
    incompatible_role_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS processed_events (
    event_id UUID PRIMARY KEY,
    event_type VARCHAR(128) NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key UUID PRIMARY KEY,
    endpoint VARCHAR(255) NOT NULL,
    payload_hash VARCHAR(64) NOT NULL,
    status_code INTEGER NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO role_permissions_projection (role_id, role_code, permissions, incompatible_role_codes) VALUES
(
    '44444444-4444-4444-8444-444444444444',
    'COURSE_ASSISTANT',
    '["lms:assignments:grade", "lms:materials:edit", "lms:course:read"]'::jsonb,
    '["STUDENT"]'::jsonb
),
(
    '55555555-5555-4555-8555-555555555555',
    'STUDENT',
    '["lms:course:read", "lms:assignments:submit"]'::jsonb,
    '["COURSE_ASSISTANT", "DEAN_GRADE_AUDITOR"]'::jsonb
),
(
    '66666666-6666-4666-8666-666666666666',
    'DEAN_GRADE_AUDITOR',
    '["grades:sheets:read", "grades:audit:export"]'::jsonb,
    '["STUDENT"]'::jsonb
)
ON CONFLICT (role_id) DO NOTHING;

-- Начальный активный грант студента Соколова на курс cs-402:
-- Позволяет сразу воспроизвести конфликт SoD при попытке назначить его COURSE_ASSISTANT на cs-402
INSERT INTO user_role_grants (
    grant_id, source_request_id, user_id, role_id, role_code, resource_scope, status, granted_at, expires_at
) VALUES
(
    '77777777-7777-4777-8777-777777777777',
    NULL,
    '11111111-1111-4111-8111-111111111111',
    '55555555-5555-4555-8555-555555555555',
    'STUDENT',
    'lms:course:cs-402',
    'ACTIVE',
    NOW(),
    NOW() + INTERVAL '365 days'
)
ON CONFLICT (grant_id) DO NOTHING;
