import importlib.util
import json
import os
import tempfile
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
from types import SimpleNamespace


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

    def test_cross_project_target_must_be_distinct(self):
        trace = deepcopy(self.trace)
        original = trace["expected_project_id"]
        trace["expected_project_id"] = "synthetic-project-other"
        for item in trace["requests"]:
            for key in ("scope_project_id", "target_project_id"):
                if item[key] == original:
                    item[key] = trace["expected_project_id"]
        with self.assertRaisesRegex(policy.PolicyError, "outside its project"):
            policy.validate_trace(trace)

    def test_sanitized_live_mode_and_invalid_identifiers(self):
        trace = deepcopy(self.trace)
        project = "a" * 32
        trace["expected_project_id"] = project
        trace["profile"]["application_credential_id"] = "b" * 32
        for item in trace["requests"]:
            item["scope_project_id"] = None if item["case"] == "anonymous_denied" else project
            item["target_project_id"] = "c" * 32 if item["case"] == "cross_project_denied" else project
        self.assertFalse(policy.validate_trace(trace, live=True)["synthetic_only"])
        with self.assertRaises(policy.PolicyError):
            policy.validate_trace(trace)
        for field in ("expected_project_id", "application_credential_id"):
            invalid = deepcopy(trace)
            holder = invalid if field == "expected_project_id" else invalid["profile"]
            holder[field] = "invalid"
            with self.assertRaises(policy.PolicyError):
                policy.validate_trace(invalid, live=True)
        next(item for item in trace["requests"] if item["case"] == "cross_project_denied")["target_project_id"] = project
        with self.assertRaises(policy.PolicyError):
            policy.validate_trace(trace, live=True)

    def test_write_authentication_failure_is_not_authorization_evidence(self):
        item = next(item for item in self.trace["requests"] if item["case"] == "write_denied")
        item["status"] = 401
        with self.assertRaisesRegex(policy.PolicyError, "object writes"):
            policy.validate_trace(self.trace)

    def test_live_project_regex_cannot_hide_behind_scope_mismatch(self):
        trace = deepcopy(self.trace)
        trace["profile"]["application_credential_id"] = "b" * 32
        with self.assertRaisesRegex(policy.PolicyError, "live project identifier"):
            policy.validate_trace(trace, live=True)

    def test_target_identifier_modes_are_enforced(self):
        cross = next(item for item in self.trace["requests"] if item["case"] == "cross_project_denied")
        cross["target_project_id"] = "arbitrary-distinct-target"
        with self.assertRaisesRegex(policy.PolicyError, "outside its project"):
            policy.validate_trace(self.trace)
        project = "a" * 32
        self.trace["expected_project_id"] = project
        self.trace["profile"]["application_credential_id"] = "b" * 32
        for item in self.trace["requests"]:
            item["scope_project_id"] = None if item["case"] == "anonymous_denied" else project
            item["target_project_id"] = "synthetic-project-other" if item is cross else project
        with self.assertRaisesRegex(policy.PolicyError, "outside its project"):
            policy.validate_trace(self.trace, live=True)

    def test_live_cli_accepts_valid_capture_and_minimizes_failure_output(self):
        project = "a" * 32
        self.trace["expected_project_id"] = project
        self.trace["profile"]["application_credential_id"] = "b" * 32
        for item in self.trace["requests"]:
            item["scope_project_id"] = None if item["case"] == "anonymous_denied" else project
            item["target_project_id"] = "c" * 32 if item["case"] == "cross_project_denied" else project
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "capture.json"
            path.write_text(json.dumps(self.trace))
            command = [sys.executable, str(ROOT / "scripts/checks/least_privilege.py"), "--live", str(path)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('"synthetic_only": false', result.stdout)
            self.assertNotIn(project, result.stdout)
            path.write_text("private-value-not-json")
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("private-value", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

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

    def test_boolean_and_malformed_status_fail_with_controlled_error(self):
        for status in (True, "200", None, [], {}):
            trace = deepcopy(self.trace)
            trace["requests"][0]["status"] = status
            with self.subTest(status=status), self.assertRaises(policy.PolicyError):
                policy.validate_trace(trace)

    def test_duplicate_cases_and_invalid_authentication_flag_are_rejected(self):
        trace = deepcopy(self.trace)
        trace["requests"][1] = deepcopy(trace["requests"][0])
        with self.assertRaisesRegex(policy.PolicyError, "unique"):
            policy.validate_trace(trace)
        trace = deepcopy(self.trace)
        trace["requests"][0]["credential_authenticated"] = 1
        with self.assertRaisesRegex(policy.PolicyError, "boolean"):
            policy.validate_trace(trace)

    def test_reader_access_rules_are_confined_to_service_project_and_containers(self):
        rules = policy.reader_access_rules("synthetic-project-cirrus")
        self.assertTrue(policy.validate_access_rules(rules, "synthetic-project-cirrus"))
        for field, value in (
            ("method", "PUT"), ("method", "DELETE"), ("service", "compute"),
            ("path", "/v1/**"),
            ("path", "/v1/AUTH_other/cirrus-photos/**"),
            ("path", "/v1/AUTH_synthetic-project-cirrus/unapproved/**"),
        ):
            changed = deepcopy(rules)
            changed[0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(policy.PolicyError):
                policy.validate_access_rules(changed, "synthetic-project-cirrus")
        for malformed in (None, {}, [], rules + rules[:1], [rules[0]] * 4):
            with self.assertRaises(policy.PolicyError):
                policy.validate_access_rules(malformed, "synthetic-project-cirrus")
        for project_id in ("", "project/**", "../other", None):
            with self.assertRaises(policy.PolicyError):
                policy.reader_access_rules(project_id)


class CredentialFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "credential.json"
        self.values = {
            "auth_type": "v3applicationcredential",
            "auth_url": "https://identity.example.invalid/v3",
            "application_credential_id": "fixture-id",
            "application_credential_secret": "fixture-value-only",
        }
        self.path.write_text(json.dumps(self.values), encoding="utf-8")
        self.path.chmod(0o600)

    def rewrite(self):
        self.path.write_text(json.dumps(self.values), encoding="utf-8")

    def test_private_application_credential_is_accepted(self):
        self.assertEqual(policy.load_service_credential(self.path), self.values)

    def test_owner_and_stat_size_guards_independently(self):
        info = self.path.stat()
        for change in ({"st_uid": info.st_uid + 1}, {"st_size": 16385}):
            fields = {key: getattr(info, key) for key in ("st_mode", "st_uid", "st_nlink", "st_size")}
            fields.update(change)
            with patch.object(policy.os, "fstat", return_value=SimpleNamespace(**fields)):
                with self.assertRaises(policy.PolicyError):
                    policy.load_service_credential(self.path)

    def test_permissions_symlink_hardlink_and_directory_are_rejected(self):
        for mode in (0o644, 0o640, 0o400, 0o666):
            self.path.chmod(mode)
            with self.subTest(mode=mode), self.assertRaises(policy.PolicyError):
                policy.load_service_credential(self.path)
        self.path.chmod(0o600)
        link = self.path.with_name("symlink.json")
        link.symlink_to(self.path)
        with self.assertRaises(policy.PolicyError):
            policy.load_service_credential(link)
        link.unlink()
        os.link(self.path, link)
        with self.assertRaises(policy.PolicyError):
            policy.load_service_credential(self.path)
        with self.assertRaises(policy.PolicyError):
            policy.load_service_credential(self.path.parent)

    def test_password_admin_token_and_plain_http_configuration_are_rejected(self):
        for key, value in (
            ("password", "fixture-password"), ("token", "fixture-token"),
            ("username", "fixture-user"), ("roles", ["admin"]),
            ("auth_type", "password"), ("auth_url", "http://identity.example.invalid/v3"),
            ("auth_url", "https://" + "user" + ":" + "fixture" + "@identity.example.invalid/v3"),
            ("auth_url", "https://identity.example.invalid/v3?secret=fixture"),
            ("auth_url", "https://identity.example.invalid/identity"),
        ):
            values = dict(self.values)
            values[key] = value
            self.path.write_text(json.dumps(values), encoding="utf-8")
            with self.subTest(key=key, value=value), self.assertRaises(policy.PolicyError):
                policy.load_service_credential(self.path)

    def test_invalid_json_and_secret_values_are_not_echoed(self):
        for raw in ("not-json fixture-value-only", "[]", "null", '"fixture-value-only"'):
            self.path.write_text(raw, encoding="utf-8")
            with self.subTest(raw=raw), self.assertRaises(policy.PolicyError) as caught:
                policy.load_service_credential(self.path)
            self.assertNotIn("fixture-value-only", str(caught.exception))

    def test_empty_control_character_oversized_and_missing_files_are_rejected(self):
        for value in ("", " ", "fixture\nvalue", 42, None):
            self.values["application_credential_secret"] = value
            self.rewrite()
            with self.subTest(value=value), self.assertRaises(policy.PolicyError):
                policy.load_service_credential(self.path)
        self.path.write_bytes(b"x" * 16385)
        with self.assertRaisesRegex(policy.PolicyError, "size limit"):
            policy.load_service_credential(self.path)
        self.path.unlink()
        with self.assertRaises(policy.PolicyError):
            policy.load_service_credential(self.path)


if __name__ == "__main__":
    unittest.main()
