"""S04-03 failure injection, offline: the scenarios of `make failure-injection-check` on an
in-memory Kafka that can go down, with the default retry policy and an injected clock.

The guard-removal tests take out one protection at a time (the retry, the DLQ routing, the
idempotency check, the alerts) and check that the injected failures notice it."""
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('failure_injection', ROOT / 'tests/integration/failure_injection.py')
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)
recognition, runner = fi.recognition, fi.runner


def run(env=None):
    env = env or fi.Offline()
    rows = fi.run(env, log=lambda line: None)
    return env, {row.scenario: row for row in rows}


def problems(rows):
    return {name: row.problems for name, row in rows.items() if row.problems}


class FailureInjectionTests(unittest.TestCase):
    def test_every_injected_failure_is_handled(self):
        _, rows = run()
        self.assertEqual(problems(rows), {})
        self.assertEqual(len(rows), 12)

    def test_transient_swift_failures_recover_once_after_backoff(self):
        env, rows = run()
        for name, retries in (('swift timeout', '2 on'), ('swift 503-once', '1 on')):
            with self.subTest(name):
                self.assertTrue(rows[name].retries.startswith(retries))
                self.assertEqual((rows[name].dlq, rows[name].recovery), ('none', 'recognition.completed=1'))
                self.assertEqual(len(rows[name].alerts), 1)
                self.assertIn('storage recovered after', rows[name].alerts[0])

    def test_permanent_swift_failures_reach_the_dlq_once_with_a_trace_and_an_alert(self):
        env, rows = run()
        failed = {f['correlation_id']: f for f in fi.mine(env.broker.records(fi.PHOTO_DLQ))}
        self.assertEqual(sorted(failed), sorted(fi.correlation(n) for n in
                                                ('503-until-fixed', 'object-deleted', 'wrong-bytes')))
        for name, code, attempt, alerts in (('503-until-fixed', 'dependency_unavailable', 4, 2),
                                            ('object-deleted', 'dependency_unavailable', 4, 2),
                                            ('wrong-bytes', 'schema_invalid', 1, 1)):
            with self.subTest(name):
                letter = failed[fi.correlation(name)]
                fi.events.contracts.validate_producer_event('delivery.failed', letter)
                self.assertEqual((letter['payload']['failure_code'], letter['payload']['attempt']), (code, attempt))
                self.assertEqual(letter['payload']['source_topic'], 'photo.stored')
                self.assertNotIn('object_ref', json.dumps(letter))
                self.assertEqual(len(rows[f'swift {name}'].alerts), alerts)
                self.assertTrue(rows[f'swift {name}'].alerts[-1].endswith(
                    f'sent to the DLQ code={code} attempt={attempt} correlation={fi.correlation(name)}'))

    def test_every_injected_failure_records_an_alert(self):
        _, rows = run()
        self.assertEqual([name for name, row in rows.items() if not row.alerts], [])

    def test_broker_outages_alert_restart_and_apply_each_record_once(self):
        _, rows = run()
        for name in ('kafka broker pause (notifications)', 'kafka broker restart (notifications)',
                     'kafka broker pause (recognition)'):
            with self.subTest(name):
                row = rows[name]
                self.assertTrue(row.retries.startswith('3 '), row.retries)  # Restarts at 2, 6 and 14 s.
                self.assertTrue(row.alerts and all('consumer stopped' in a for a in row.alerts))
                self.assertTrue(row.dlq.startswith('0 records'))

    def test_a_killed_consumer_restarts_without_a_second_effect(self):
        _, rows = run()
        for point in fi.KILL_POINTS:
            row = rows[f'consumer SIGKILL {point} (notifications)']
            with self.subTest(point):
                self.assertEqual(row.problems, [])
                self.assertIn('requests=3 inbox=3 sent=3', row.recovery)
                # The resend after the outbox crash point carries the same event ID.
                self.assertIn('notification.requested=4 (3 event IDs)', row.recovery)

    def test_the_recognition_crash_keeps_stable_ids(self):
        _, rows = run()
        row = rows['recognition worker crash after publish (simulated)']
        self.assertIn('result IDs=1, job IDs=1, recognizer calls=2', row.recovery)
        self.assertEqual(len(row.alerts), 1)
        self.assertIn('restarted from the last committed offset', row.alerts[0])

    def test_the_supervisor_gives_up_after_its_attempts(self):
        alerts = []

        def never():
            raise RuntimeError('broker gone')
        with self.assertRaises(RuntimeError):
            fi.supervise(never, sleep=lambda s: None, rand=lambda: 0.5, alert=alerts.append, log=alerts.append)
        self.assertEqual(len(alerts), fi.SUPERVISOR.max_attempts - 1)


class ClientErrorAlertTests(unittest.TestCase):
    def test_one_alert_per_error_until_recovery(self):
        alerts, lines = [], []
        errors = runner.ClientErrors(alerts.append, lines.append)

        class Error:
            def __init__(self, name):
                self._name = name

            def name(self):
                return self._name

            def str(self):
                return f'synthetic {self._name}'
        for name in ('_ALL_BROKERS_DOWN', '_ALL_BROKERS_DOWN', '_TRANSPORT'):
            errors(Error(name))
        self.assertEqual(alerts, ['kafka client error _ALL_BROKERS_DOWN: synthetic _ALL_BROKERS_DOWN',
                                  'kafka client error _TRANSPORT: synthetic _TRANSPORT'])
        errors.recovered()
        errors.recovered()
        self.assertEqual(lines, ['kafka recovered after _ALL_BROKERS_DOWN, _TRANSPORT'])
        errors(Error('_ALL_BROKERS_DOWN'))
        self.assertEqual(len(alerts), 3)

    def test_a_slow_broker_hand_off_alerts(self):
        import tempfile
        for stall, expected in ((runner.BROKER_STALL_SECONDS, 0), (0, 2)):
            with self.subTest(stall=stall), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(runner, 'BROKER_STALL_SECONDS', stall):
                kafka, alerts = fi.reliability.FakeKafka(), []
                kafka.send(fi.finalizations('stall', 1))
                conn = fi.store.connect(str(Path(tmp) / 'n.db'))
                try:
                    runner.run(kafka, 'fake:9092', conn, idle_seconds=0, log=lambda line: None, alert=alerts.append)
                finally:
                    conn.close()
                # Two records handed off: the finalization and its notification.requested.
                self.assertEqual(len([a for a in alerts if 'broker hand-off' in a]), expected)

    def test_the_clients_get_the_error_callback(self):
        configs = []

        class Kafka:
            def Producer(self, config):
                configs.append(config)

        def callback(error):
            return None
        runner.producer(Kafka(), 'fake:9092', on_error=callback)
        runner.producer(Kafka(), 'fake:9092')
        self.assertIs(configs[0]['error_cb'], callback)
        self.assertNotIn('error_cb', configs[1])


class GuardRemovalTests(unittest.TestCase):
    """Each protection taken out on its own; the injected failures must notice."""

    def test_without_the_retry_transient_swift_failures_go_to_the_dlq(self):
        def once(worker, message, **_):
            return worker.handle(message.key(), message.value(), partition=message.partition(),
                                 offset=message.offset())
        with mock.patch.object(recognition, 'decide', once):
            _, rows = run()
        for name in ('swift timeout', 'swift 503-once'):
            self.assertTrue(rows[name].problems, name)

    def test_without_the_dlq_routing_permanent_failures_are_lost(self):
        decide = recognition.decide

        def no_dlq(*args, **kwargs):
            decision = decide(*args, **kwargs)
            return replace(decision, records=tuple(r for r in decision.records if r[0] != recognition.DLQ_TOPIC))
        with mock.patch.object(recognition, 'decide', no_dlq):
            _, rows = run()
        for name in ('swift 503-until-fixed', 'swift object-deleted', 'swift wrong-bytes'):
            self.assertTrue(any('DLQ' in p for p in rows[name].problems), name)

    def test_without_the_idempotency_check_a_redelivered_photo_is_recognized_twice(self):
        with mock.patch.object(recognition.RecognitionWorker, 'remember', lambda self, decision: None):
            _, rows = run()
        self.assertTrue(any('results' in p or 'duplicate' in p for p in rows['swift timeout'].problems),
                        rows['swift timeout'].problems)

    def test_without_the_notifications_receipt_a_killed_consumer_cannot_restart(self):
        # The receipt is the first of three guards (receipt, business key, primary key): without
        # it the re-read record hits the request's primary key and stops the consumer.
        with mock.patch.object(fi.handlers, 'record_receipt', lambda *a, **k: None), \
                mock.patch.object(fi.handlers, 'bound_requests', lambda *a, **k: []):
            _, rows = run()
        self.assertTrue(any(p for name, row in rows.items() if name.startswith('consumer SIGKILL')
                            for p in row.problems))

    def test_without_the_exhaustion_alert_the_check_fails(self):
        decide = recognition.decide

        def silent(*args, **kwargs):
            kwargs['alert'] = lambda line: None
            return decide(*args, **kwargs)
        with mock.patch.object(recognition, 'decide', silent):
            _, rows = run()
        self.assertTrue(any('alerts' in p for p in rows['swift 503-until-fixed'].problems))

    def test_without_the_recovery_alert_the_check_fails(self):
        decide = recognition.decide

        def quiet_recovery(*args, **kwargs):
            alert = kwargs.get('alert')
            kwargs['alert'] = lambda line: None if 'recovered after' in line else alert(line)
            return decide(*args, **kwargs)
        with mock.patch.object(recognition, 'decide', quiet_recovery):
            _, rows = run()
        for name in ('swift timeout', 'swift 503-once'):
            self.assertTrue(any('alerts' in p for p in rows[name].problems), name)

    def test_without_the_dlq_alert_the_check_fails(self):
        process = recognition.process_message

        def no_dlq_alert(*args, **kwargs):
            alert = kwargs.get('alert')
            kwargs['alert'] = lambda line: None if 'sent to the DLQ' in line else alert(line)
            return process(*args, **kwargs)
        with mock.patch.object(recognition, 'process_message', no_dlq_alert):
            _, rows = run()
        self.assertTrue(any('alerts' in p for p in rows['swift wrong-bytes'].problems))

    def test_without_the_supervisor_alert_an_outage_goes_unnoticed(self):
        with mock.patch.object(fi, 'supervise', lambda run_once, **k: fi.retry.attempt(
                lambda n: run_once(), fi.SUPERVISOR, transient=lambda e: True, sleep=k['sleep'],
                rand=k['rand']) and (None, 0)):
            _, rows = run()
        self.assertIn('no alert for the outage', rows['kafka broker pause (notifications)'].problems)


if __name__ == '__main__':
    unittest.main()
