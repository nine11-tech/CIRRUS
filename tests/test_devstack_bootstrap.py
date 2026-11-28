import importlib.util
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "devstack_bootstrap", ROOT / "scripts/bootstrap/devstack.py"
)
bootstrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrapper)
TEMPLATE = (ROOT / "infrastructure/devstack/local.conf.example").read_text(encoding="utf-8")


class DevStackBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.devstack_dir = Path(self.temp.name) / "devstack"
        self.environment = {
            "DEVSTACK_DIR": str(self.devstack_dir),
            "DEVSTACK_REVISION": "1" * 40,
            "HEAT_REVISION": "2" * 40,
            "HOST_IP": "192.0.2.10",
            ("ADMIN_" + "PASSWORD"): "CirrusFixture123456",
        }
        self.credential_key = "ADMIN_" + "PASSWORD"
        self.credential_value = self.environment[self.credential_key]
        self.head = ""
        self.stack_calls = 0
        self.commands = []

    def runner(self, args, **kwargs):
        self.commands.append((args, kwargs))
        if args[:2] == ["git", "clone"]:
            self.devstack_dir.mkdir(parents=True)
            (self.devstack_dir / ".git").mkdir()
            stack = self.devstack_dir / "stack.sh"
            stack.write_text("#!/bin/sh\n", encoding="utf-8")
            stack.chmod(0o700)
            return SimpleNamespace(returncode=0, stdout="")
        if args[0] == "git" and "remote" in args:
            return SimpleNamespace(returncode=0, stdout=bootstrapper.DEVSTACK_REPOSITORY + "\n")
        if args[0] == "git" and "status" in args:
            return SimpleNamespace(returncode=0, stdout="")
        if args[0] == "git" and "rev-parse" in args:
            if not self.head:
                return SimpleNamespace(returncode=128, stdout="")
            return SimpleNamespace(returncode=0, stdout=self.head + "\n")
        if args[0] == "git" and "checkout" in args:
            self.head = args[-1]
            return SimpleNamespace(returncode=0, stdout="")
        if args[0] == "sudo":
            self.assertNotIn("ADMIN_PASSWORD", kwargs["env"])
            return SimpleNamespace(returncode=0, stdout="")
        if args == ["./stack.sh"]:
            self.stack_calls += 1
            self.assertNotIn("ADMIN_PASSWORD", kwargs["env"])
            return SimpleNamespace(returncode=0, stdout=self.credential_value + "\nstacked\n")
        return SimpleNamespace(returncode=0, stdout="")

    def settings(self):
        return bootstrapper.load_settings(self.environment)

    def test_all_missing_settings_are_reported_together(self):
        with self.assertRaises(bootstrapper.BootstrapError) as caught:
            bootstrapper.load_settings({})
        for name in bootstrapper.REQUIRED:
            self.assertIn(name, str(caught.exception))

    def test_invalid_pins_address_and_password_fail_before_commands(self):
        cases = (
            ("DEVSTACK_REVISION", "floating"),
            ("HEAT_REVISION", "a" * 39),
            ("HOST_IP", "not-an-address"),
            ("HOST_IP", "2001:db8::1"),
            ("ADMIN_PASSWORD", "contains spaces"),
        )
        for key, value in cases:
            with self.subTest(key=key, value=value):
                changed = dict(self.environment, **{key: value})
                with self.assertRaises(bootstrapper.BootstrapError):
                    bootstrapper.load_settings(changed)

    def test_rendered_config_uses_pins_and_secret_without_emitting_it(self):
        rendered = bootstrapper.render_local_conf(TEMPLATE, self.settings())
        self.assertIn("HOST_IP=192.0.2.10", rendered)
        self.assertIn("enable_plugin heat https://opendev.org/openstack/heat " + "2" * 40, rendered)
        self.assertIn("DATA_DIR=/opt/stack/data", rendered)
        self.assertNotIn("REPLACE_WITH", rendered)

    def test_bootstrap_is_private_and_idempotent_with_stubbed_commands(self):
        first = bootstrapper.bootstrap(self.settings(), TEMPLATE, runner=self.runner, user_id=1000,
                                       which=lambda _name: "/usr/bin/stub")
        config = self.devstack_dir / "local.conf"
        state = bootstrapper.state_path(self.devstack_dir)
        self.assertIn("completed", first)
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.credential_value, state.read_text(encoding="utf-8"))
        self.assertNotIn(self.credential_value, first)
        calls_before = self.stack_calls
        second = bootstrapper.bootstrap(self.settings(), TEMPLATE, runner=self.runner, user_id=1000,
                                        which=lambda _name: "/usr/bin/stub")
        self.assertIn("already completed", second)
        self.assertEqual(self.stack_calls, calls_before)

    def test_root_and_modified_local_config_are_refused(self):
        with self.assertRaisesRegex(bootstrapper.BootstrapError, "non-root"):
            bootstrapper.bootstrap(self.settings(), TEMPLATE, runner=self.runner, user_id=0,
                                   which=lambda _name: "/usr/bin/stub")
        self.devstack_dir.mkdir()
        (self.devstack_dir / "local.conf").write_text("user data\n", encoding="utf-8")
        with self.assertRaisesRegex(bootstrapper.BootstrapError, "differs from generated"):
            bootstrapper.ensure_local_conf(
                self.devstack_dir, bootstrapper.render_local_conf(TEMPLATE, self.settings()))
        self.assertEqual((self.devstack_dir / "local.conf").read_text(encoding="utf-8"), "user data\n")

    def test_dirty_checkout_is_refused_before_checkout_or_stack(self):
        def dirty_runner(args, **kwargs):
            if args[:2] == ["git", "clone"]:
                self.devstack_dir.mkdir(parents=True)
                (self.devstack_dir / ".git").mkdir()
                return SimpleNamespace(returncode=0, stdout="")
            if "remote" in args:
                return SimpleNamespace(returncode=0, stdout=bootstrapper.DEVSTACK_REPOSITORY + "\n")
            if "status" in args:
                return SimpleNamespace(returncode=0, stdout=" M stack.sh\n")
            self.fail("bootstrap ran a command after detecting a dirty checkout")

        with self.assertRaisesRegex(bootstrapper.BootstrapError, "local changes"):
            bootstrapper.bootstrap(self.settings(), TEMPLATE, runner=dirty_runner, user_id=1000,
                                   which=lambda _name: "/usr/bin/stub")
        self.assertEqual(self.stack_calls, 0)

    def test_template_must_have_exactly_one_of_each_placeholder(self):
        with self.assertRaisesRegex(bootstrapper.BootstrapError, "exactly one"):
            bootstrapper.render_local_conf(TEMPLATE.replace("HOST_IP=REPLACE_WITH_LOCAL_LINUX_GUEST_IP\n", ""),
                                           self.settings())

    def test_command_failure_redacts_secret_from_error(self):
        def failed(args, **_kwargs):
            return SimpleNamespace(returncode=1, stdout="failure " + self.credential_value)

        with self.assertRaises(bootstrapper.BootstrapError) as caught:
            bootstrapper.command(failed, ["stack.sh"], sensitive_value=self.credential_value)
        self.assertNotIn(self.credential_value, str(caught.exception))
        self.assertIn("[REDACTED]", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
