"""Fast, offline checks for the S03-19 rehearsal boundaries and values."""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import tempfile
import io
from contextlib import redirect_stderr

from scripts.checks import ha_postgresql, ha_kafka

import jsonschema


ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "infrastructure/kubernetes/ha-data"


class HAConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.values = json.loads((CHART / "values.yaml").read_text())
        cls.schema = json.loads((CHART / "values.schema.json").read_text())

    def test_values_and_rejection(self):
        jsonschema.validate(self.values, self.schema)
        bad = dict(self.values)
        bad["kafka"] = {**self.values["kafka"], "replicationFactor": 1}
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, self.schema)
        bad["kafka"] = self.values["kafka"]
        bad["postgresql"] = {**self.values["postgresql"], "standbyReplicas": 0}
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, self.schema)

    def test_replication_and_resources(self):
        pg, kafka = self.values["postgresql"], self.values["kafka"]
        self.assertEqual(pg["primaryReplicas"], 1)
        self.assertGreaterEqual(pg["standbyReplicas"], 1)
        self.assertEqual(pg["walLevel"], "replica")
        self.assertGreaterEqual(kafka["replicationFactor"], 2)
        self.assertLessEqual(kafka["minInsyncReplicas"], kafka["replicationFactor"])
        self.assertLessEqual(kafka["replicationFactor"], kafka["replicas"])
        for component in (pg, kafka):
            self.assertIn("requests", component["resources"])
            self.assertIn("limits", component["resources"])
            self.assertTrue(component["storage"])
            self.assertIn("@sha256:", component["image"])

    def test_pdb_selectors_and_secret_reference(self):
        template = (CHART / "templates/pdb.yaml").read_text()
        self.assertIn("app.kubernetes.io/component: postgresql", template)
        self.assertIn("app.kubernetes.io/component: kafka", template)
        self.assertEqual(self.values["pdb"]["kafkaMinAvailable"], 2)
        self.assertEqual(self.values["pdb"]["postgresqlMinAvailable"], 1)
        self.assertEqual(self.values["postgresql"]["authRef"], "cirrus-postgres-ha")
        self.assertNotIn("password:", (CHART / "values.yaml").read_text().lower())

    def test_isolated_compose(self):
        compose = (ROOT / "infrastructure/compose/ha-kafka.yaml").read_text()
        for node in (1, 2, 3):
            self.assertIn(f"  kafka{node}:\n", compose)
            self.assertIn(f"KAFKA_NODE_ID: {node}", compose)
            self.assertIn(f"  kafka{node}-data:\n", compose)
        self.assertNotIn("    ports:", compose)
        self.assertIn("@sha256:", compose)

    def compose_text(self):
        return (ROOT / "infrastructure/compose/ha-kafka.yaml").read_text()

    def test_compose_brokers_log_on_their_named_volumes(self):
        self.assertEqual(ha_kafka.check_storage(self.compose_text()), [])

    def test_compose_without_a_log_dir_fails(self):
        # The file before #210: no KAFKA_LOG_DIRS, so the image logs to /tmp in the container layer.
        text = self.compose_text().replace("    KAFKA_LOG_DIRS: /var/lib/kafka/data/kraft\n", "")
        problems = ha_kafka.check_storage(text)
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("kafka1: log dir /tmp/kafka-logs is on no volume", problems[0])

    def test_compose_log_dir_at_the_volume_root_fails(self):
        text = self.compose_text().replace("KAFKA_LOG_DIRS: /var/lib/kafka/data/kraft", "KAFKA_LOG_DIRS: /var/lib/kafka/data")
        self.assertIn("is the root of volume kafka1-data", ha_kafka.check_storage(text)[0])

    def test_compose_log_dir_under_an_unmounted_image_volume_fails(self):
        # The chart's old layout in Compose: the volume one level up, the logs in the image VOLUME.
        text = self.compose_text().replace(":/var/lib/kafka/data]", ":/var/lib/kafka]")
        self.assertIn("is on the image VOLUME /var/lib/kafka/data, not on its named volume",
                      ha_kafka.check_storage(text)[0])

    def test_compose_log_dir_on_a_bind_mount_fails(self):
        text = self.compose_text().replace("[kafka2-data:/var/lib/kafka/data]", "[./kafka2:/var/lib/kafka/data]")
        self.assertEqual(ha_kafka.check_storage(text),
                         ["kafka2: log dir /var/lib/kafka/data/kraft is on volume ./kafka2, not on its named volume"])

    def test_a_service_log_dir_overrides_the_shared_one(self):
        text = self.compose_text().replace("      KAFKA_NODE_ID: 3\n",
                                           "      KAFKA_NODE_ID: 3\n      KAFKA_LOG_DIRS: /tmp/kraft\n")
        self.assertEqual(ha_kafka.check_storage(text), ["kafka3: log dir /tmp/kraft is on no volume, so the named volume stays empty"])

    def test_image_facts_match_the_render_check(self):
        spec = importlib.util.spec_from_file_location("k8s_render", ROOT / "scripts/checks/k8s_render.py")
        k8s = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(k8s)
        self.assertEqual(ha_kafka.IMAGE_VOLUMES, k8s.DATA_DIRS[("cirrus-kafka", "kafka")][2])

    def test_rehearsal_refuses_a_bad_file_before_starting(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "ha-kafka.yaml"
            bad.write_text(self.compose_text().replace("    KAFKA_LOG_DIRS: /var/lib/kafka/data/kraft\n", ""))
            with patch.object(ha_kafka, "FILE", str(bad)), patch.object(ha_kafka, "compose") as compose:
                with self.assertRaisesRegex(RuntimeError, "not be on the brokers' volumes"):
                    ha_kafka.rehearse()
            compose.assert_not_called()


class HALifecycleTests(unittest.TestCase):
    def test_standby_configuration_rejects_credential_without_disclosing_it(self):
        marker = "synthetic-marker"
        with tempfile.TemporaryDirectory() as root:
            config = Path(root) / "postgresql.auto.conf"
            config.write_text("primary_conninfo = 'passfile=/private/passfile'\n")
            ha_postgresql.check_standby_configuration(config, marker)
            config.write_text(marker)
            with self.assertRaises(RuntimeError) as error:
                ha_postgresql.check_standby_configuration(config, marker)
            self.assertNotIn(marker, str(error.exception))

    @unittest.skipUnless(__import__("os").name == "posix", "POSIX file permissions required")
    def test_passfile_is_private(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "passfile"
            ha_postgresql.write_passfile(path, 1234, "synthetic-marker")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_postgres_waits_have_independent_monotonic_budgets(self):
        with patch.object(ha_postgresql.time, "monotonic", side_effect=[0, 29, 30, 100, 129, 130]), patch.object(ha_postgresql.time, "sleep"):
            for message in ("streaming timeout", "fixture timeout"):
                with self.assertRaisesRegex(AssertionError, message):
                    ha_postgresql.wait_for(lambda: False, message)

    def test_password_input_and_failure_are_sanitized(self):
        marker = "synthetic-secret-marker"
        with patch.object(ha_postgresql.subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr=marker)) as run:
            with self.assertRaises(RuntimeError) as error:
                ha_postgresql.provision_password("psql", Path("/private"), 1234, {}, marker)
        self.assertNotIn(marker, str(error.exception))
        self.assertNotIn(marker, repr(run.call_args.args[0]))
        self.assertEqual(run.call_args.kwargs["input"], marker + "\n" + marker + "\n")
        self.assertTrue(run.call_args.kwargs["start_new_session"])

    def test_postgres_cleanup_attempts_both_and_preserves_on_failure(self):
        for failed in (set(), {"primary"}, {"standby"}, {"primary", "standby"}):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as parent:
                root = Path(parent) / "owned"
                root.mkdir()
                primary, standby = root / "primary", root / "standby"
                running = {primary, standby}
                attempts = []

                def status(args, **kwargs):
                    return SimpleNamespace(returncode=0 if Path(args[2]) in running else 3)

                def ctl(path, *args):
                    attempts.append(path.name)
                    if path.name in failed:
                        raise RuntimeError("injected stop failure")
                    running.remove(path)

                with patch.object(ha_postgresql.subprocess, "run", side_effect=status):
                    result = ha_postgresql.cleanup_instances("pg_ctl", root, (standby, primary), {primary, standby}, ctl)
                self.assertEqual(attempts, ["standby", "primary"])
                self.assertEqual(set(result), failed)
                self.assertEqual(root.exists(), bool(failed))

    def test_postgres_partial_start_and_uncertain_status(self):
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent) / "owned"
            root.mkdir()
            primary, standby = root / "primary", root / "standby"
            with patch.object(ha_postgresql.subprocess, "run", return_value=SimpleNamespace(returncode=4)):
                result = ha_postgresql.cleanup_instances("pg_ctl", root, (standby, primary), {primary}, lambda *args: self.fail("uncertain status"))
            self.assertEqual(result, ["primary"])
            self.assertTrue(root.exists())

    def test_postgres_start_failure_preserved_when_cleanup_uncertain(self):
        with tempfile.TemporaryDirectory() as parent:
            root = Path(parent) / "owned"
            root.mkdir()
            output = io.StringIO()
            def run(args, **kwargs):
                if "start" in args:
                    raise RuntimeError("original start failure")
                if args[0] == "initdb":
                    (root / "primary").mkdir()
                return ""
            with patch.object(ha_postgresql.os, "geteuid", return_value=1000), patch.object(ha_postgresql, "binary", side_effect=lambda name: name), patch.object(ha_postgresql.tempfile, "mkdtemp", return_value=str(root)), patch.object(ha_postgresql, "free_port", return_value=1234), patch.object(ha_postgresql, "run", side_effect=run), patch.object(ha_postgresql.subprocess, "run", return_value=SimpleNamespace(returncode=4)), redirect_stderr(output):
                with self.assertRaisesRegex(RuntimeError, "original start failure"):
                    ha_postgresql.rehearse()
            self.assertTrue(root.exists())
            self.assertIn(str(root), output.getvalue())
            self.assertIn("cleanup unconfirmed", output.getvalue())

    def test_kafka_compose_is_absolute_and_project_scoped(self):
        self.assertTrue(Path(ha_kafka.FILE).is_absolute())
        with patch.object(ha_kafka.subprocess, "run") as run:
            ha_kafka.compose("down", "--volumes")
        args = run.call_args.args[0]
        self.assertEqual(args[:4], ["docker", "compose", "-p", ha_kafka.PROJECT])
        self.assertIn(ha_kafka.FILE, args)

    def test_pdb_schema_rejects_invalid_types_and_negative_values(self):
        values = json.loads((CHART / "values.yaml").read_text())
        schema = json.loads((CHART / "values.schema.json").read_text())
        for value in (-1, 1.5, "2"):
            for key in ("postgresqlMinAvailable", "kafkaMinAvailable"):
                bad = {**values, "pdb": {**values["pdb"], key: value}}
                with self.subTest(key=key, value=value), self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate(bad, schema)

    def test_kafka_runner_write_order_and_cleanup_failures(self):
        initial = [(0, "fixture-001:alpha"), (1, "fixture-002:beta")]
        recovered = initial + [(2, "fixture-003:while-leader-down")]
        for rehearsal_fails in (False, True):
            for cleanup_fails in (False, True):
                with self.subTest(rehearsal_fails=rehearsal_fails, cleanup_fails=cleanup_fails):
                    calls = []
                    def compose(*args, **kwargs):
                        calls.append(args)
                        if args[0] == "up" and rehearsal_fails:
                            return SimpleNamespace(returncode=1, stderr="injected start error", stdout="")
                        if args[0] == "down" and cleanup_fails:
                            return SimpleNamespace(returncode=1)
                        return SimpleNamespace(returncode=0)
                    def cli(node, script, *args, **kwargs):
                        calls.append((script, kwargs.get("input")))
                        return SimpleNamespace(returncode=0, stdout="")
                    def description(*args):
                        if any(c[0] == "start" for c in calls):
                            return "Leader: 2 Isr: 1,2,3"
                        if any(c[0] == "stop" for c in calls):
                            return "Leader: 2 Isr: 2,3"
                        return "Leader: 1 Isr: 1,2,3"
                    with patch.object(ha_kafka, "compose", side_effect=compose), patch.object(ha_kafka, "cli", side_effect=cli), patch.object(ha_kafka, "description", side_effect=description), patch.object(ha_kafka, "wait_for", side_effect=lambda predicate: predicate()), patch.object(ha_kafka, "consume", side_effect=[initial, recovered, recovered]), patch.object(ha_kafka.subprocess, "run", return_value=SimpleNamespace(stdout="")) as docker_run, patch("sys.stderr"):
                        if rehearsal_fails:
                            with self.assertRaisesRegex(RuntimeError, "injected start error"):
                                ha_kafka.rehearse()
                        elif cleanup_fails:
                            with self.assertRaisesRegex(RuntimeError, "cleanup unconfirmed"):
                                ha_kafka.rehearse()
                        else:
                            self.assertEqual(ha_kafka.rehearse()["count"], 3)
                    self.assertIn(("down", "--volumes", "--remove-orphans"), calls)
                    if not cleanup_fails:
                        self.assertEqual(docker_run.call_count, 3)
                        for command in docker_run.call_args_list:
                            self.assertIn(f"label=com.docker.compose.project={ha_kafka.PROJECT}", command.args[0])
                        self.assertIn("--all", docker_run.call_args_list[0].args[0])
                    if not rehearsal_fails:
                        stop = next(i for i, c in enumerate(calls) if c[0] == "stop")
                        write = next(i for i, c in enumerate(calls) if c[0] == "kafka-console-producer" and c[1] == "fixture-003:while-leader-down\n")
                        restart = next(i for i, c in enumerate(calls) if c[0] == "start")
                        self.assertLess(stop, write)
                        self.assertLess(write, restart)

    def test_kafka_teardown_exception_preserves_original_failure(self):
        def compose(*args, **kwargs):
            if args[0] == "up":
                return SimpleNamespace(returncode=1, stderr="original rehearsal error", stdout="")
            raise OSError("injected teardown error")
        output = io.StringIO()
        with patch.object(ha_kafka, "compose", side_effect=compose), redirect_stderr(output):
            with self.assertRaisesRegex(RuntimeError, "original rehearsal error"):
                ha_kafka.rehearse()
        self.assertIn("cleanup unconfirmed", output.getvalue())
        self.assertIn(ha_kafka.PROJECT, output.getvalue())


if __name__ == "__main__":
    unittest.main()
