import ast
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
contract_tree = ast.parse((ROOT / "scripts/checks/swift_contract.py").read_text(encoding="utf-8"))
contract_defaults = next(
    ast.literal_eval(node.value) for node in contract_tree.body
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == "EXPECTED_OUTPUT" for target in node.targets
    )
)


class SwiftContainerPlanTests(unittest.TestCase):
    def test_defaults_are_private_and_non_destructive(self):
        plan = planner.mock_plan({})
        self.assertEqual(plan, planner.mock_plan(planner.load("swift-private-valid.json")))
        self.assertEqual(set(plan["containers"]), {"photos", "references"})
        self.assertEqual(plan["default_retention_seconds"],
                         contract_defaults["default_retention_seconds"])
        self.assertEqual(planner.DEFAULT_CONTAINERS["photos"]["name"],
                         contract_defaults["photo_container_name"])
        self.assertEqual(planner.DEFAULT_CONTAINERS["references"]["name"],
                         contract_defaults["reference_container_name"])
        for container in plan["containers"].values():
            self.assertEqual(container["read_acl"], "")
            self.assertEqual(container["write_acl"], "")
            self.assertTrue(container["private_by_default"])
            self.assertFalse(container["force_destroy"])

    def test_scoped_keystone_acl_is_supported(self):
        container = planner.mock_plan(planner.load("swift-private-scoped-acl.json"))["containers"]["photos"]
        self.assertEqual(container["read_acl"], "77b8f82565f14814bece56e50c4c240f:*")
        self.assertEqual(container["write_acl"], "member")
        self.assertTrue(container["no_public_access"])
        self.assertFalse(container["private_by_default"])

    def test_public_and_unscoped_wildcard_acls_fail_closed(self):
        for fixture in ("swift-public-acl.json", "swift-wildcard-acl.json",
                        "swift-hyphenated-keystone-id.json"):
            with self.subTest(fixture=fixture):
                with self.assertRaisesRegex(ValueError, "public ACLs are forbidden"):
                    planner.mock_plan(planner.load(fixture))

    def test_bad_names_empty_map_and_malformed_acls_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid lowercase"):
            planner.mock_plan(planner.load("swift-invalid-name.json"))
        with self.assertRaisesRegex(ValueError, "photos and references"):
            planner.mock_plan({"containers": {}})
        for acl in (".r:example.org", "not-a-valid-uuid:*"):
            with self.subTest(acl=acl):
                with self.assertRaisesRegex(ValueError, "public ACLs are forbidden"):
                    planner.mock_plan({"containers": {
                        "photos": {"name": "cirrus-photos", "read_acl": acl},
                        "references": {"name": "cirrus-references"},
                    }})

    def test_duplicate_names_and_invalid_retention_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "names must be distinct"):
            planner.mock_plan(planner.load("swift-duplicate-container-names.json"))
        for value in (0, -1, 1.5, float("inf"), True, "86400"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "retention"):
                planner.mock_plan({"default_retention_seconds": value})

    def test_acl_length_limit_is_enforced(self):
        long_acl = "member," * 86
        with self.assertRaisesRegex(ValueError, "must be a short string"):
            planner.mock_plan({"containers": {
                "photos": {"name": "cirrus-photos", "read_acl": long_acl},
                "references": {"name": "cirrus-references"},
            }})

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

    def test_module_safety_guards_are_checked_offline(self):
        replacements = {
            "force_destroy": ('force_destroy   = false', 'force_destroy   = true'),
            "credential_scan": ('container_read  = each.value.read_acl', 'container_read  = "https://bad.example/token"'),
        }
        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory)
            for path in MODULE.glob("*.tf"):
                (module / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            text = (module / "main.tf").read_text(encoding="utf-8")
            (module / "main.tf").write_text(text.replace(*replacements["force_destroy"]), encoding="utf-8")
            errors = planner.module_errors(module)
        self.assertTrue(any("force_destroy = false" in error for error in errors))

        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory)
            for path in MODULE.glob("*.tf"):
                (module / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            text = (module / "main.tf").read_text(encoding="utf-8")
            (module / "main.tf").write_text(text.replace(*replacements["credential_scan"]), encoding="utf-8")
            errors = planner.module_errors(module)
        self.assertTrue(any("URL or credential" in error for error in errors))

        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory)
            for path in MODULE.glob("*.tf"):
                (module / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            errors = planner.module_errors(module)
        self.assertTrue(any("checksummed lock" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
