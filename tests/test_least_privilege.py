import importlib.util
from copy import deepcopy
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "least_privilege", ROOT / "scripts/checks/least_privilege.py"
)
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class LeastPrivilegeTests(unittest.TestCase):
    def setUp(self):
        self.trace = policy.load("swift-least-privilege-valid.json")

    def test_valid_scoped_reader_trace_passes(self):
        result = policy.validate_trace(self.trace)
        self.assertEqual(result["role_names"], ["cirrus-swift-reader"])
        self.assertTrue(result["synthetic_only"])
        self.assertEqual(result["requests"]["scoped_read"], 200)
        self.assertEqual(result["requests"]["anonymous_denied"], 401)

    def test_anonymous_swift_get_must_be_denied(self):
        with self.assertRaisesRegex(policy.PolicyError, "anonymous Swift object GET"):
            policy.validate_trace(policy.load("swift-least-privilege-public.json"))

    def test_write_and_cross_project_read_must_be_denied(self):
        trace = deepcopy(self.trace)
        item = next(request for request in trace["requests"] if request["case"] == "write_denied")
        item["status"] = 201
        with self.assertRaisesRegex(policy.PolicyError, "object writes"):
            policy.validate_trace(trace)

        trace = deepcopy(self.trace)
        item = next(request for request in trace["requests"] if request["case"] == "cross_project_denied")
        item["status"] = 200
        with self.assertRaisesRegex(policy.PolicyError, "outside its project"):
            policy.validate_trace(trace)

    def test_unscoped_admin_and_password_profiles_fail_closed(self):
        for edit, message in (
            (lambda profile: profile.update(auth_type="password"), "application credential"),
            (lambda profile: profile.update(role_names=["admin"]), "dedicated Swift reader role"),
            (lambda profile: profile.update(extra_password="synthetic-only"), "raw credentials are forbidden"),
            (lambda profile: profile.update(credential_ref=""), "runtime secret store"),
        ):
            with self.subTest(message=message):
                trace = deepcopy(self.trace)
                edit(trace["profile"])
                with self.assertRaisesRegex(policy.PolicyError, message):
                    policy.validate_trace(trace)

    def test_raw_token_fields_in_responses_are_rejected(self):
        trace = deepcopy(self.trace)
        trace["requests"][0]["access_token"] = "not-a-real-token"
        with self.assertRaisesRegex(policy.PolicyError, "tokens and headers are forbidden"):
            policy.validate_trace(trace)

    def test_missing_duplicate_or_non_synthetic_scope_fails(self):
        trace = deepcopy(self.trace)
        trace["requests"] = trace["requests"][:-1]
        with self.assertRaisesRegex(policy.PolicyError, "exactly four"):
            policy.validate_trace(trace)
        trace = deepcopy(self.trace)
        trace["expected_project_id"] = "project-real"
        with self.assertRaisesRegex(policy.PolicyError, "synthetic project"):
            policy.validate_trace(trace)


if __name__ == "__main__":
    unittest.main()
