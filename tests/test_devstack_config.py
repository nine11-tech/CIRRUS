import importlib.util
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "devstack_config", ROOT / "scripts/checks/devstack_config.py")
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)
CONFIG = (ROOT / "infrastructure/devstack/local.conf.example").read_text()
REVISIONS = (ROOT / "infrastructure/devstack/revisions.env").read_text()


class DevStackConfigTests(unittest.TestCase):
    def test_repository_specification_passes(self):
        self.assertEqual(validator.check(ROOT), [])

    def test_each_required_service_group_is_enforced(self):
        markers = {"Keystone": "enable_service key", "Nova": "n-api",
                   "Neutron": "q-svc", "Glance": "g-api", "Swift": "s-proxy"}
        for name, marker in markers.items():
            with self.subTest(service=name):
                changed = CONFIG.replace(marker, "removed-service", 1)
                self.assertTrue(any(name in error for error in validator.check_text(changed, REVISIONS)))

    def test_heat_plugin_and_exact_pin_are_required(self):
        changed = CONFIG.replace("enable_plugin heat", "# enable_plugin heat", 1)
        self.assertTrue(any("Heat" in error for error in validator.check_text(changed, REVISIONS)))
        heat_sha = validator.assignments(REVISIONS)["HEAT_REVISION"]
        floating = REVISIONS.replace(heat_sha, "stable/2026.1")
        self.assertTrue(any("40-character" in error for error in validator.check_text(CONFIG, floating)))

    def test_missing_setting_fixture_fails(self):
        changed = CONFIG.replace("SWIFT_REPLICAS=1\n", "")
        self.assertIn("single-host Swift must set SWIFT_REPLICAS=1",
                      validator.check_text(changed, REVISIONS))

    def test_template_cannot_contain_populated_secrets(self):
        changed = CONFIG.replace("REPLACE_WITH_GENERATED_LOCAL_SECRET", "unsafe-password", 1)
        self.assertTrue(any("secret-free placeholder" in error
                            for error in validator.check_text(changed, REVISIONS)))

    def test_files_missing_from_bootstrap_bundle_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(len(validator.check(Path(temp))), 2)


if __name__ == "__main__":
    unittest.main()
