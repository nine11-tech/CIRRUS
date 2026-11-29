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

    def test_later_disable_service_removes_required_services(self):
        cases = {
            "Swift": "disable_service s-proxy\n",
            "Heat": "disable_service h-eng h-api\n",
        }
        for service, command in cases.items():
            with self.subTest(service=service):
                errors = validator.check_text(CONFIG + command, REVISIONS)
                self.assertTrue(any(error.startswith(service + " missing") for error in errors), errors)

    def test_disable_all_services_clears_the_effective_service_set(self):
        errors = validator.check_text(CONFIG + "disable_all_services\n", REVISIONS)
        # Heat is added later when DevStack sources plugin settings; the core
        # services cleared from localrc remain missing.
        for service in set(validator.SERVICE_GROUPS) - {"Heat"}:
            with self.subTest(service=service):
                self.assertTrue(any(error.startswith(service + " missing") for error in errors), errors)
        self.assertFalse(any(error.startswith("Heat missing") for error in errors), errors)

    def test_explicit_disable_cannot_be_reenabled_later(self):
        changed = CONFIG + "disable_service s-proxy\nenable_service s-proxy\n"
        errors = validator.check_text(changed, REVISIONS)
        self.assertTrue(any(error.startswith("Swift missing") for error in errors), errors)

    def test_heat_plugin_settings_load_after_localrc_and_honor_disables(self):
        # The plugin registration itself does not enable Heat during localrc.
        # Its later settings phase enables services unless localrc disabled one.
        errors = validator.check_text(CONFIG + "disable_all_services\n", REVISIONS)
        self.assertFalse(any(error.startswith("Heat missing") for error in errors), errors)
        errors = validator.check_text(CONFIG + "disable_service h-api\n", REVISIONS)
        self.assertTrue(any(error.startswith("Heat missing") for error in errors), errors)

    def test_negated_service_tokens_are_rejected(self):
        for command in (
            "enable_service -s-proxy\n",
            "disable_service -h-api\n",
            "enable_service placement-api,-s-proxy\n",
        ):
            with self.subTest(command=command):
                errors = validator.check_text(CONFIG + command, REVISIONS)
                self.assertTrue(any("unsupported local.conf syntax" in error for error in errors), errors)

    def test_direct_service_list_assignments_are_rejected(self):
        cases = (
            "ENABLED_SERVICES=key\n",
            "ENABLED_SERVICES+=,-s-proxy\n",
            "DISABLED_SERVICES=s-proxy\n",
            "export ENABLED_SERVICES=key\n",
        )
        for assignment in cases:
            with self.subTest(assignment=assignment):
                errors = validator.check_text(CONFIG + assignment, REVISIONS)
                self.assertTrue(any("unsupported local.conf syntax" in error for error in errors), errors)

    def test_shell_forms_outside_the_supported_subset_are_rejected(self):
        cases = (
            "enable_service key; ENABLED_SERVICES=key\n",
            "eval ENABLED_SERVICES=key\n",
            "unset ENABLED_SERVICES\n",
            "NEG=-s-proxy\nenable_service $NEG\n",
            "SWIFT_REPLICAS=1; ENABLED_SERVICES=key\n",
            "NAME=$(printf unsafe)\n",
            "NAME=${OTHER}\n",
            "enable_service 's-proxy'\n",
        )
        for shell_form in cases:
            with self.subTest(shell_form=shell_form):
                errors = validator.check_text(CONFIG + shell_form, REVISIONS)
                self.assertTrue(any("unsupported local.conf syntax" in error for error in errors), errors)

    def test_assignment_prefix_cannot_hide_service_commands(self):
        for line in ("CHECK=value disable_service s-proxy", "CHECK=value disable_all_services"):
            with self.subTest(line=line):
                errors = validator.check_text(CONFIG + line + "\n", REVISIONS)
                self.assertTrue(any("unsupported local.conf syntax" in error for error in errors), errors)

    def test_only_one_exact_localrc_section_is_accepted(self):
        cases = (
            CONFIG.replace("[[local|localrc]]\n", "[[extra|notes]]\n[[local|localrc]]\n", 1),
            CONFIG.replace("enable_plugin heat", "[[local|other]]\nenable_plugin heat", 1),
            CONFIG.replace("[[local|localrc]]", " [[local|localrc]]", 1),
            CONFIG.replace("[[local|localrc]]\n", "# comment\nSWIFT_REPLICAS=1\n[[local|localrc]]\n", 1),
        )
        for changed in cases:
            with self.subTest(config=changed[:100]):
                errors = validator.check_text(changed, REVISIONS)
                self.assertTrue(any("section" in error or "outside" in error or "first meaningful" in error
                                    for error in errors), errors)

    def test_line_continuations_and_whitespace_are_rejected(self):
        changed = CONFIG.replace("SWIFT_REPLICAS=1", "DEST=/opt/stack\\\nSWIFT_REPLICAS=1", 1)
        errors = validator.check_text(changed, REVISIONS)
        self.assertTrue(any("continuation" in error for error in errors), errors)
        for line in ("SWIFT_REPLICAS=1 ", " SWIFT_REPLICAS=1"):
            with self.subTest(line=line):
                changed = CONFIG.replace("SWIFT_REPLICAS=1", line, 1)
                errors = validator.check_text(changed, REVISIONS)
                self.assertTrue(any("unsupported local.conf syntax" in error for error in errors), errors)

    def test_file_reader_rejects_non_lf_and_non_ascii_record_boundaries(self):
        malformed = []
        for separator in ("\f", "\r", "\v", "\u2028"):
            malformed.append((
                f"comment separator {separator!r}",
                CONFIG.replace(
                    "enable_service s-proxy",
                    f"# note{separator}enable_service s-proxy",
                    1,
                ).encode("utf-8"),
            ))
        for separator in ("\f", "\u0085", "\u3000"):
            malformed.append((
                f"command separator {separator!r}",
                (CONFIG + f"{separator}#;disable_all_services\n").encode("utf-8"),
            ))

        for label, config_bytes in malformed:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                bundle = root / "infrastructure/devstack"
                bundle.mkdir(parents=True)
                (bundle / "local.conf.example").write_bytes(config_bytes)
                (bundle / "revisions.env").write_bytes(
                    (ROOT / "infrastructure/devstack/revisions.env").read_bytes()
                )
                errors = validator.check(root)
                self.assertTrue(any("printable ASCII and LF" in error for error in errors), errors)

    def test_check_text_rejects_non_ascii_characters(self):
        changed = CONFIG.replace("enable_service s-proxy", "# note\u2028enable_service s-proxy", 1)
        self.assertTrue(any("printable ASCII and LF" in error
                            for error in validator.check_text(changed, REVISIONS)))

    def test_plain_variable_references_and_template_sections_remain_supported(self):
        self.assertTrue(validator.supported_line("[[local|localrc]]"))
        self.assertTrue(validator.supported_line("DATABASE_PASSWORD=$ADMIN_PASSWORD"))
        self.assertFalse(validator.supported_line("export DATABASE_PASSWORD=$ADMIN_PASSWORD"))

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
