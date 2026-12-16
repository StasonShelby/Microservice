from __future__ import annotations

import unittest
from shared.domain_rules import (
    can_transition_request_status,
    check_sod_conflict,
    compute_payload_hash,
    create_hs256_jwt,
    evaluate_abac_rules,
    scopes_overlap,
    verify_hs256_jwt,
)


class TestDomainRules(unittest.TestCase):
    def test_sod_conflict_detected_on_same_scope(self):
        active_grants = [
            {
                "status": "ACTIVE",
                "roleCode": "STUDENT",
                "resourceScope": "lms:course:cs-402",
                "incompatibleRoleCodes": ["COURSE_ASSISTANT"],
            }
        ]
        err = check_sod_conflict(
            new_role_code="COURSE_ASSISTANT",
            new_resource_scope="lms:course:cs-402",
            new_incompatible_role_codes=["STUDENT"],
            active_grants=active_grants,
        )
        self.assertIsNotNone(err)
        self.assertIn("SoD", err)

    def test_sod_allows_different_course_scope(self):
        active_grants = [
            {
                "status": "ACTIVE",
                "roleCode": "STUDENT",
                "resourceScope": "lms:course:cs-402",
                "incompatibleRoleCodes": ["COURSE_ASSISTANT"],
            }
        ]
        err = check_sod_conflict(
            new_role_code="COURSE_ASSISTANT",
            new_resource_scope="lms:course:cs-101",
            new_incompatible_role_codes=["STUDENT"],
            active_grants=active_grants,
        )
        self.assertIsNone(err)

    def test_sod_symmetric_check_detects_reverse_incompatibility(self):
        active_grants = [
            {
                "status": "ACTIVE",
                "roleCode": "DEAN_GRADE_AUDITOR",
                "resourceScope": "*",
                "incompatibleRoleCodes": ["STUDENT"],
            }
        ]
        err = check_sod_conflict(
            new_role_code="STUDENT",
            new_resource_scope="lms:course:cs-402",
            new_incompatible_role_codes=[],
            active_grants=active_grants,
        )
        self.assertIsNotNone(err)

    def test_sod_ignores_revoked_and_expired_grants(self):
        active_grants = [
            {
                "status": "REVOKED",
                "roleCode": "STUDENT",
                "resourceScope": "lms:course:cs-402",
                "incompatibleRoleCodes": ["COURSE_ASSISTANT"],
            },
            {
                "status": "EXPIRED",
                "roleCode": "STUDENT",
                "resourceScope": "lms:course:cs-402",
                "incompatibleRoleCodes": ["COURSE_ASSISTANT"],
            },
        ]
        err = check_sod_conflict(
            new_role_code="COURSE_ASSISTANT",
            new_resource_scope="lms:course:cs-402",
            new_incompatible_role_codes=["STUDENT"],
            active_grants=active_grants,
        )
        self.assertIsNone(err)

    def test_saga_state_machine_transitions(self):
        self.assertTrue(can_transition_request_status("PENDING_APPROVAL", "PROVISIONING"))
        self.assertTrue(can_transition_request_status("PROVISIONING", "APPROVED_AND_ACTIVE"))
        self.assertTrue(can_transition_request_status("PROVISIONING", "PROVISIONING_RETRY_PENDING"))
        self.assertTrue(can_transition_request_status("PROVISIONING", "PROVISIONING_FAILED"))
        self.assertTrue(can_transition_request_status("PENDING_APPROVAL", "CANCELLED_USER_EXPELLED"))
        self.assertFalse(can_transition_request_status("APPROVED_AND_ACTIVE", "PROVISIONING_FAILED"))
        self.assertFalse(can_transition_request_status("REJECTED", "PROVISIONING"))
        self.assertFalse(can_transition_request_status("PROVISIONING_FAILED", "APPROVED_AND_ACTIVE"))
        self.assertFalse(can_transition_request_status("CANCELLED_USER_EXPELLED", "PROVISIONING"))

    def test_idempotency_payload_hash_canonical(self):
        h1 = compute_payload_hash({"a": 1, "b": "hello"})
        h2 = compute_payload_hash({"b": "hello", "a": 1})
        h3 = compute_payload_hash({"a": 2, "b": "hello"})
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)

    def test_jwt_create_and_verify(self):
        secret = "test-secret-key"
        token = create_hs256_jwt({"iss": "edu-portal-key", "sub": "u1", "role": "DEAN_STAFF", "exp": 2000000000}, secret)
        claims = verify_hs256_jwt(token, secret, now_ts=1764000000)
        self.assertEqual(claims["sub"], "u1")
        self.assertEqual(claims["role"], "DEAN_STAFF")
        with self.assertRaises(ValueError):
            verify_hs256_jwt(token, "wrong-secret", now_ts=1764000000)
        with self.assertRaises(ValueError):
            verify_hs256_jwt(token, secret, now_ts=2100000000)

    def test_abac_policy_evaluation(self):
        catalog = {
            "STUDENT": "55555555-5555-4555-8555-555555555555",
            "DEAN_GRADE_AUDITOR": "66666666-6666-4666-8666-666666666666",
        }
        res = evaluate_abac_rules(
            category="STUDENT",
            org_unit_id="22222222-2222-4222-8222-222222222222",
            course_year=4,
            group_codes=["КТбо4-8"],
            role_catalog=catalog,
        )
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["roleCode"], "STUDENT")
        self.assertEqual(res[0]["resourceScope"], "lms:group:ктбо4-8")
        self.assertTrue(scopes_overlap("lms:course:cs-402", "*"))


if __name__ == "__main__":
    unittest.main()
