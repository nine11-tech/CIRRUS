import importlib.util
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "infrastructure/terraform/swift-containers"
spec = importlib.util.spec_from_file_location(
    "swift_container_plan", ROOT / "scripts/checks/swift_container_plan.py"
)
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)


class SwiftContainerPlanTests(unittest.TestCase):
    def test_defaults_are_private_and_non_destructive(self):
        plan = planner.mock_plan({})
        self.assertEqual(plan, planner.mock_plan(planner.load("swift-private-valid.json")))
        self.assertEqual(set(plan["containers"]), {"student_photos", "attendance_photos"})
        for container in plan["containers"].values():
            self.assertEqual(container["read_acl"], "")
            self.assertEqual(container["write_acl"], "")
            self.assertTrue(container["private_by_default"])
            self.assertFalse(container["force_destroy"])

    def test_scoped_keystone_acl_is_supported(self):
        container = planner.mock_plan(planner.load("swift-private-scoped-acl.json"))["containers"]["restricted"]
        self.assertEqual(container["read_acl"], "12345678-1234-1234-1234-123456789abc:*")
        self.assertEqual(container["write_acl"], "member")
        self.assertTrue(container["no_public_access"])
        self.assertFalse(container["private_by_default"])

    def test_public_and_unscoped_wildcard_acls_fail_closed(self):
        for fixture in ("swift-public-acl.json", "swift-wildcard-acl.json"):
            with self.subTest(fixture=fixture):
                with self.assertRaisesRegex(ValueError, "public ACLs are forbidden"):
                    planner.mock_plan(planner.load(fixture))

    def test_bad_names_empty_map_and_malformed_acls_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid lowercase"):
            planner.mock_plan(planner.load("swift-invalid-name.json"))
        with self.assertRaisesRegex(ValueError, "at least one"):
            planner.mock_plan({"containers": {}})
        for acl in (".r:example.org", "not-a-valid-uuid:*"):
            with self.subTest(acl=acl):
                with self.assertRaisesRegex(ValueError, "public ACLs are forbidden"):
                    planner.mock_plan({"containers": {"x": {"name": "cirrus-x", "read_acl": acl}}})

    def test_module_has_pinned_provider_and_explicit_private_contract(self):
        self.assertEqual(planner.module_errors(), [])
        self.assertEqual(planner.validate(), planner.mock_plan({}))

    def test_missing_lock_and_public_acl_drift_are_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory)
            for path in MODULE.glob("*.tf"):
                text = path.read_text(encoding="utf-8")
                if path.name == "main.tf":
                    text = text.replace('container_read  = each.value.read_acl', 'container_read  = ".r:*"')
                (module / path.name).write_text(text, encoding="utf-8")
            errors = planner.module_errors(module)
        self.assertTrue(any("container_read = each.value.read_acl" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
