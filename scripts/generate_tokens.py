#!/usr/bin/env python3
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from shared.domain_rules import create_hs256_jwt

SECRET = os.getenv("JWT_SECRET", "edu-portal-super-secret-jwt-key-2026-32bytes")
ISS = "edu-portal-key"
EXP = 1924905600

USERS = [
    ("STUDENT", "11111111-1111-4111-8111-111111111111", "a.sokolov@edu-portal.ru", "Соколов Артём Андреевич"),
    ("DEAN_STAFF", "99999999-9999-4999-8999-999999999999", "v.petrov@edu-portal.ru", "Петров Виктор Иванович"),
    ("SYSTEM_ADMIN", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "admin@edu-portal.ru", "Смирнов Алексей Олегович"),
    ("LMS_SERVICE", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "lms-svc@edu-portal.ru", "LMS Portal Module"),
]

if __name__ == "__main__":
    for role, sub, email, name in USERS:
        token = create_hs256_jwt(
            {"iss": ISS, "sub": sub, "role": role, "email": email, "name": name, "iat": 1764000000, "exp": EXP},
            SECRET,
        )
        print(f"=== {role} ({email}) ===")
        print(token)
        print()
