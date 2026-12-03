import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch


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
        self.assertIn("enable_plugin heat https://opendev.org/openstack/heat "
                      + self.settings().heat_revision, rendered)
        self.assertIn("DATA_DIR=/opt/stack/data", rendered)
        self.assertNotIn("REPLACE_WITH", rendered)

    def test_rendered_config_is_checked_for_all_required_services(self):
        unsafe = TEMPLATE.replace("enable_service n-api n-cpu n-cond n-sch n-novnc n-api-meta\n", "")
        with self.assertRaisesRegex(bootstrapper.BootstrapError, "Nova missing required services"):
            bootstrapper.render_local_conf(unsafe, self.settings())

    def _local_devstack_origin(self):
        origin = Path(self.temp.name) / "origin"
        origin.mkdir()
        subprocess.run(["git", "init", "-q", str(origin)], check=True)
        subprocess.run(["git", "-C", str(origin), "config", "user.name", "CIRRUS test"], check=True)
        subprocess.run(["git", "-C", str(origin), "config", "user.email", "test@example.invalid"], check=True)
        stack = origin / "stack.sh"
        stack.write_text("#!/bin/sh\necho local-stack\n", encoding="utf-8")
        stack.chmod(0o700)
        subprocess.run(["git", "-C", str(origin), "add", "stack.sh"], check=True)
        subprocess.run(["git", "-C", str(origin), "commit", "-qm", "fixture"], check=True)
        commit = subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"],
                                check=True, capture_output=True, text=True).stdout.strip()
        return origin, commit

    def _settings_for_local_commit(self, commit):
        current = self.settings()
        return bootstrapper.Settings(
            self.devstack_dir, commit, current.heat_revision, current.host_ip, current.admin_value,
        )

    def test_fresh_real_git_clone_checks_out_before_cleanliness_and_runs_stack(self):
        origin, commit = self._local_devstack_origin()
        settings = self._settings_for_local_commit(commit)
        stack_calls = []

        def runner(args, **kwargs):
            if args[0] == "sudo":
                return SimpleNamespace(returncode=0, stdout="")
            if args == ["./stack.sh"]:
                stack_calls.append(args)
                return SimpleNamespace(returncode=0, stdout="local-stack\n" + self.credential_value)
            return subprocess.run(args, **kwargs)

        with patch.object(bootstrapper, "DEVSTACK_REPOSITORY", str(origin)):
            result = bootstrapper.bootstrap(
                settings, TEMPLATE, runner=runner, user_id=1000,
                which=lambda _name: "/usr/bin/test-tool",
            )
        self.assertEqual(len(stack_calls), 1)
        self.assertIn("completed", result)
        self.assertEqual(subprocess.run(["git", "-C", str(self.devstack_dir), "rev-parse", "HEAD"],
                                        check=True, capture_output=True, text=True).stdout.strip(), commit)
        logs = list(Path(self.temp.name).glob("devstack-cirrus-stack-*.log"))
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].stat().st_mode & 0o777, 0o600)
        log_text = logs[0].read_text(encoding="utf-8")
        self.assertIn("local-stack", log_text)
        self.assertNotIn(self.credential_value, log_text)

    def test_existing_clean_real_git_checkout_is_accepted(self):
        origin, commit = self._local_devstack_origin()
        subprocess.run(["git", "clone", "-q", "--no-checkout", str(origin), str(self.devstack_dir)], check=True)
        subprocess.run(["git", "-C", str(self.devstack_dir), "checkout", "-q", "--detach", commit], check=True)
        settings = self._settings_for_local_commit(commit)
        with patch.object(bootstrapper, "DEVSTACK_REPOSITORY", str(origin)):
            bootstrapper.ensure_checkout(settings, "", subprocess.run)
        clean = subprocess.run(["git", "-C", str(self.devstack_dir), "status", "--porcelain"],
                               check=True, capture_output=True, text=True).stdout
        self.assertEqual(clean, "")

    def test_dirty_existing_real_git_checkout_is_refused(self):
        origin, commit = self._local_devstack_origin()
        subprocess.run(["git", "clone", "-q", str(origin), str(self.devstack_dir)], check=True)
        (self.devstack_dir / "stack.sh").write_text("#!/bin/sh\necho altered\n", encoding="utf-8")
        settings = self._settings_for_local_commit(commit)
        with patch.object(bootstrapper, "DEVSTACK_REPOSITORY", str(origin)):
            with self.assertRaisesRegex(bootstrapper.BootstrapError, "local changes"):
                bootstrapper.ensure_checkout(settings, "", subprocess.run)

    def test_renamed_real_git_checkout_reports_only_the_new_path(self):
        origin, commit = self._local_devstack_origin()
        subprocess.run(["git", "clone", "-q", str(origin), str(self.devstack_dir)], check=True)
        subprocess.run(["git", "-C", str(self.devstack_dir), "mv", "stack.sh", "renamed.sh"],
                       check=True)
        settings = self._settings_for_local_commit(commit)
        with patch.object(bootstrapper, "DEVSTACK_REPOSITORY", str(origin)):
            with self.assertRaisesRegex(bootstrapper.BootstrapError, "local changes") as caught:
                bootstrapper.ensure_checkout(settings, "", subprocess.run)
        self.assertIn("renamed.sh", str(caught.exception))
        self.assertNotIn("stack.sh", str(caught.exception))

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

    def test_symlinked_local_config_is_refused_without_modifying_target(self):
        self.devstack_dir.mkdir()
        target = Path(self.temp.name) / "outside.conf"
        target.write_text("preserve this file\n", encoding="utf-8")
        (self.devstack_dir / "local.conf").symlink_to(target)
        with self.assertRaisesRegex(bootstrapper.BootstrapError, "symbolic link"):
            bootstrapper.ensure_local_conf(
                self.devstack_dir, bootstrapper.render_local_conf(TEMPLATE, self.settings()))
        self.assertEqual(target.read_text(encoding="utf-8"), "preserve this file\n")

    def test_dirty_checkout_is_refused_before_checkout_or_stack(self):
        def dirty_runner(args, **kwargs):
            if "remote" in args:
                return SimpleNamespace(returncode=0, stdout=bootstrapper.DEVSTACK_REPOSITORY + "\n")
            if "status" in args:
                return SimpleNamespace(returncode=0, stdout=" M stack.sh\0")
            self.fail("bootstrap ran a command after detecting a dirty checkout")

        self.devstack_dir.mkdir()
        (self.devstack_dir / ".git").mkdir()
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

    def test_install_failure_keeps_a_private_redacted_log_path(self):
        (self.devstack_dir / ".git").mkdir(parents=True)
        (self.devstack_dir / "stack.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.devstack_dir / "stack.sh").chmod(0o700)

        def failed_runner(args, **kwargs):
            if args[0] == "sudo":
                return SimpleNamespace(returncode=0, stdout="")
            if args == ["./stack.sh"]:
                return SimpleNamespace(returncode=1,
                                       stdout="install failed " + self.credential_value)
            return self.runner(args, **kwargs)

        # Use a completed, clean fake checkout so this test isolates stack logging.
        self.head = self.settings().devstack_revision
        with self.assertRaises(bootstrapper.BootstrapError) as caught:
            bootstrapper.bootstrap(self.settings(), TEMPLATE, runner=failed_runner, user_id=1000,
                                   which=lambda _name: "/usr/bin/stub")
        message = str(caught.exception)
        self.assertIn("see private log", message)
        self.assertNotIn(self.credential_value, message)
        log_path = Path(message.rsplit(" ", 1)[-1])
        self.assertEqual(log_path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.credential_value, log_path.read_text(encoding="utf-8"))
        self.assertIn("[REDACTED]", log_path.read_text(encoding="utf-8"))

    def test_real_subprocess_logs_redact_before_disk_on_success_failure_and_interruption(self):
        for outcome in ("success", "failure", "interruption"):
            with self.subTest(outcome=outcome):
                log = Path(self.temp.name) / (outcome + ".log")
                log.touch(mode=0o600)
                code = ("import os,sys; "
                        "assert 'ADMIN_PASSWORD' not in os.environ; "
                        "os.write(1, b'x'*8190 + sys.argv[1].encode() + b' diagnostic\\n'); "
                        "sys.exit(int(sys.argv[2]))")

                def runner(args, **kwargs):
                    result = subprocess.run(args, **kwargs)
                    if outcome == "interruption":
                        raise KeyboardInterrupt
                    return result

                arguments = [sys.executable, "-c", code, self.credential_value,
                             "1" if outcome == "failure" else "0"]
                with patch.dict(bootstrapper.os.environ, {self.credential_key: self.credential_value}):
                    if outcome == "interruption":
                        with self.assertRaises(KeyboardInterrupt):
                            bootstrapper.command(runner, arguments, sensitive_value=self.credential_value,
                                                 log_path=log)
                    elif outcome == "failure":
                        with self.assertRaisesRegex(bootstrapper.BootstrapError, "private log"):
                            bootstrapper.command(runner, arguments, sensitive_value=self.credential_value,
                                                 log_path=log)
                    else:
                        bootstrapper.command(runner, arguments, sensitive_value=self.credential_value,
                                             log_path=log)
                data = log.read_bytes()
                self.assertNotIn(self.credential_value.encode(), data)
                self.assertIn(b"[REDACTED] diagnostic", data)
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_partial_secret_on_interruption_is_redacted(self):
        log = Path(self.temp.name) / "partial.log"
        log.touch(mode=0o600)

        def interrupted(_args, **kwargs):
            kwargs["stdout"].write(b"diagnostic " + self.credential_value[:15].encode())
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            bootstrapper.command(interrupted, ["fixture"], sensitive_value=self.credential_value,
                                 log_path=log)
        self.assertEqual(log.read_bytes(), b"diagnostic [REDACTED]")

    def test_real_subprocess_does_not_wait_for_background_child_holding_log_pipe(self):
        log = Path(self.temp.name) / "background.log"
        log.touch(mode=0o600)
        pid_file = Path(self.temp.name) / "background.pid"
        script = (
            "import subprocess,sys; "
            "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']); "
            "open(sys.argv[1],'w').write(str(child.pid))"
        )
        start = time.monotonic()
        try:
            with self.assertRaisesRegex(bootstrapper.BootstrapError, "background output open"):
                bootstrapper.command(subprocess.run, [sys.executable, "-c", script, str(pid_file)],
                                     sensitive_value=self.credential_value, log_path=log)
        finally:
            if pid_file.exists():
                try:
                    os.kill(int(pid_file.read_text(encoding="ascii")), signal.SIGTERM)
                except ProcessLookupError:
                    pass
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.0)

    def test_real_subprocess_bounds_continuously_writing_background_child(self):
        log = Path(self.temp.name) / "background-writer.log"
        log.touch(mode=0o600)
        pid_file = Path(self.temp.name) / "background-writer.pid"
        stopped_file = Path(self.temp.name) / "background-writer.stopped"
        child_code = (
            "import os,signal,sys,time; "
            "signal.signal(signal.SIGTERM, lambda *_: (open(sys.argv[1],'w').write('stopped'), sys.exit(0))); "
            "exec('while True:\\n os.write(1,b\\\"background-output\\\\n\\\"); time.sleep(0.05)')"
        )
        parent_code = (
            "import subprocess,sys; "
            "child=subprocess.Popen([sys.executable,'-c',sys.argv[2],sys.argv[3]]); "
            "open(sys.argv[1],'w').write(str(child.pid))"
        )
        start = time.monotonic()
        with self.assertRaisesRegex(bootstrapper.BootstrapError, "background output open"):
            bootstrapper.command(
                subprocess.run,
                [sys.executable, "-c", parent_code, str(pid_file), child_code, str(stopped_file)],
                sensitive_value=self.credential_value, log_path=log,
            )
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.0)
        self.assertIn(b"background-output", log.read_bytes())
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        self.assertTrue(stopped_file.exists(), "leftover writer was not terminated")

    def test_sigint_during_real_subprocess_preserves_only_redacted_log(self):
        log = Path(self.temp.name) / "signal.log"
        log.touch(mode=0o600)
        child = ("import os,signal,sys,time; "
                 "os.write(1, sys.argv[1].encode() + b' signal-diagnostic\\n'); "
                 "os.kill(os.getppid(), signal.SIGINT); time.sleep(20)")
        parent = """
import importlib.util, pathlib, subprocess, sys
spec = importlib.util.spec_from_file_location('fixture_bootstrap', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
try:
    module.command(subprocess.run, [sys.executable, '-c', sys.argv[4], sys.argv[3]],
                   sensitive_value=sys.argv[3], log_path=pathlib.Path(sys.argv[2]))
except KeyboardInterrupt:
    sys.exit(0)
sys.exit(1)
"""
        result = subprocess.run(
            [sys.executable, "-c", parent, str(ROOT / "scripts/bootstrap/devstack.py"),
             str(log), self.credential_value, child], capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.credential_value.encode(), log.read_bytes())
        self.assertIn(b"[REDACTED] signal-diagnostic", log.read_bytes())

    def test_commit_probe_excludes_admin_credential(self):
        (self.devstack_dir / ".git").mkdir(parents=True)
        settings = self.settings()
        probed = []

        def runner(args, **kwargs):
            self.assertNotIn(self.credential_key, kwargs["env"])
            if "remote" in args:
                return SimpleNamespace(returncode=0, stdout=bootstrapper.DEVSTACK_REPOSITORY)
            if "status" in args:
                return SimpleNamespace(returncode=0, stdout="")
            if "cat-file" in args:
                probed.append(True)
                return SimpleNamespace(returncode=0, stdout="")
            if "rev-parse" in args:
                return SimpleNamespace(returncode=0, stdout=settings.devstack_revision if probed else "0" * 40)
            return SimpleNamespace(returncode=0, stdout="")

        with patch.dict(bootstrapper.os.environ, {self.credential_key: self.credential_value}):
            bootstrapper.ensure_checkout(settings, "", runner)
        self.assertTrue(probed)


if __name__ == "__main__":
    unittest.main()
