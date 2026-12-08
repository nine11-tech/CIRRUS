"""Real loopback HTTP adapters and existing Kafka/domain adapters with telemetry."""
from contextlib import closing, contextmanager
from copy import deepcopy
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock

from scripts.kafka import events
from scripts.observability.rehearsal import CORRELATION, SyntheticProof
from services.auth.fake import MODULE, PROJECT, demo_credential, demo_validator
from services.auth.http import Operation, auth_server
from services.auth.policy import Scope
from services.observability.collector import Collector
from services.observability.context import current
from services.observability.metrics import Metrics, metrics_server
from services.observability.telemetry import Telemetry
from services.recognition.worker import DeliveryNotConfirmed, RecognitionWorker, process_message
from services.students.http import students_server


class HTTPInstrumentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validator = demo_validator()
        cls.auth_telemetry = Telemetry('auth', environment='test', sink=lambda _: None)
        cls.students_telemetry = Telemetry('students', environment='test', sink=lambda _: None)
        cls.db = Mock()
        cls.db.execute.return_value.fetchall.return_value = [{'module_id': MODULE, 'module_name': 'Synthetic Module'}]

        @contextmanager
        def connect():
            yield cls.db

        cls.students = students_server(('127.0.0.1', 0), connect, cls.validator, project_id=PROJECT,
                                       telemetry=cls.students_telemetry)

        def downstream(_identity, _params, _body):
            with closing(HTTPConnection(*cls.students.server_address, timeout=3)) as client:
                headers = dict(current().http_headers(), Authorization='Bearer ' + demo_credential('teacher'))
                client.request('GET', '/api/v1/students/modules', headers=headers)
                response = client.getresponse()
                return response.status, json.loads(response.read())

        proxy = Operation('students', 'GET', '/modules', downstream, resolve_scope=lambda _: Scope(PROJECT, MODULE))
        cls.auth = auth_server(('127.0.0.1', 0), cls.validator, lambda _: Scope(PROJECT, MODULE),
                               extra_operations=(proxy,), telemetry=cls.auth_telemetry)
        cls.threads = []
        for server in (cls.auth, cls.students):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            cls.threads.append(thread)
        cls.addClassCleanup(cls.close_servers)

    @classmethod
    def close_servers(cls):
        for server in (cls.auth, cls.students):
            server.shutdown()
            server.server_close()
        for thread in cls.threads:
            thread.join(timeout=3)

    def setUp(self):
        self.collector, self.observed = Collector(), threading.Event()
        def sink(line):
            self.collector(line)
            if json.loads(line)['service'] == 'auth':
                self.observed.set()
        self.auth_telemetry.sink = self.students_telemetry.sink = sink
        self.auth_telemetry.metrics, self.students_telemetry.metrics = Metrics(), Metrics()
        self.db.reset_mock()

    def request(self, path='/api/v1/auth/me', *, correlation=CORRELATION, extra=None):
        headers = {'Authorization': 'Bearer ' + demo_credential('teacher'), 'X-Correlation-ID': correlation}
        headers.update(extra or {})
        with closing(HTTPConnection(*self.auth.server_address, timeout=3)) as client:
            client.request('GET', path, headers=headers)
            response = client.getresponse()
            result = response.status, dict(response.headers), json.loads(response.read())
        self.assertTrue(self.observed.wait(timeout=2), 'HTTP telemetry did not reach the sink')
        return result

    def test_real_http_correlation_and_w3c_parent_propagation(self):
        parent = '00-' + '1' * 32 + '-' + '2' * 16 + '-01'
        status, headers, payload = self.request('/api/v1/students/modules', extra={'traceparent': parent})
        self.assertEqual(status, 200)
        self.assertEqual(headers['X-Correlation-ID'], CORRELATION)
        self.assertEqual(payload, {'items': [{'module_id': MODULE, 'module_name': 'Synthetic Module'}]})
        records = {record['service']: record for record in self.collector.records()}
        self.assertEqual(set(records), {'auth', 'students'})
        self.assertEqual(records['auth']['correlation_id'], records['students']['correlation_id'])
        self.assertEqual(records['students']['trace_id'], '1' * 32)
        self.assertEqual(records['students']['parent_span_id'], records['auth']['span_id'])
        self.assertEqual(records['auth']['parent_span_id'], '2' * 16)
        self.assertIsNone(current())

    def test_invalid_correlation_is_rejected_and_never_echoed_in_telemetry(self):
        status, headers, payload = self.request(correlation='invalid correlation')
        self.assertEqual(status, 400)
        self.assertNotEqual(headers['X-Correlation-ID'], 'invalid correlation')
        self.assertEqual(payload['correlation_id'], headers['X-Correlation-ID'])
        self.assertNotIn('invalid correlation', json.dumps(self.collector.records()))
        self.db.execute.assert_not_called()

    def test_authorization_query_and_exception_details_are_not_logged(self):
        sensitive = 'synthetic-private-content'
        self.request('/api/v1/auth/me?private=' + sensitive, extra={'Authorization': 'Bearer ' + sensitive})
        text = json.dumps(self.collector.records())
        self.assertNotIn(sensitive, text)
        self.assertNotIn('Authorization', text)
        self.assertIn('validation', text)

    def test_unauthorized_still_enforces_auth_and_emits_rejected_metric(self):
        status, _headers, _payload = self.request(extra={'Authorization': 'Bearer invalid'})
        self.assertEqual(status, 401)
        self.assertIn('outcome="rejected"} 1', self.auth_telemetry.metrics.render())
        self.assertEqual(self.collector.records()[0]['error_category'], 'authorization')

    def test_unavailable_sink_does_not_change_http_result(self):
        def broken(_line):
            self.observed.set()
            raise OSError('synthetic-private-detail')
        self.auth_telemetry.sink = broken
        status, _headers, payload = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(payload['subject_id'], 'synthetic-teacher')
        # Event is raised before the drop counter in this callback; synchronize
        # through the request handler's next request to observe completed work.
        self.auth_telemetry.sink = lambda line: (self.collector(line), self.observed.set())
        self.observed.clear()
        self.request()
        self.assertIn('reason="sink_unavailable"} 1', self.auth_telemetry.metrics.render())

    def test_metrics_endpoint_is_real_and_loopback_only(self):
        from services.observability.context import InvalidTelemetry
        with self.assertRaises(InvalidTelemetry):
            metrics_server(('0.0.0.0', 0), self.auth_telemetry.metrics)
        self.request()
        with metrics_server(('127.0.0.1', 0), self.auth_telemetry.metrics) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                    client.request('GET', '/metrics')
                    response = client.getresponse()
                    text = response.read().decode()
                    self.assertEqual(response.status, 200)
                    self.assertIn('version=0.0.4', response.headers['Content-Type'])
                    self.assertIn('# TYPE cirrus_operations_total counter', text)
                    self.assertNotIn(CORRELATION, text)
            finally:
                server.shutdown()
                thread.join(timeout=3)


class WorkerInstrumentationTests(unittest.TestCase):
    def test_notifications_documented_cli_directory_remains_supported(self):
        root = Path(__file__).resolve().parents[1]
        env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        result = subprocess.run([sys.executable, '-m', 'notifications', '--help'],
                                cwd=root / 'services/notifications', env=env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--bootstrap', result.stdout)

    def test_telemetry_preserves_business_event_bytes(self):
        scenario = SyntheticProof()
        key, value = events.encode('photo.stored', scenario.photo)
        options = {'make_id': lambda: 'synthetic-independent-event', 'now': lambda: '2027-01-15T08:00:00Z'}
        plain = RecognitionWorker(scenario.worker.storage, lambda _: 'completed', **options)
        observed = RecognitionWorker(scenario.worker.storage, lambda _: 'completed',
                                      telemetry=scenario.recognition, **options)
        before = deepcopy(scenario.photo)
        first = plain.handle(key, value, partition=0, offset=0)
        second = observed.handle(key, value, partition=0, offset=0)
        self.assertEqual(first.records, second.records)
        self.assertEqual(scenario.photo, before)

    def test_duplicate_processing_does_not_publish_again_or_lose_correlation(self):
        scenario = SyntheticProof()
        scenario.process()
        source_key, source_value = events.encode('photo.stored', scenario.photo)
        decision = scenario.worker.handle(source_key, source_value, partition=0, offset=0, attempt=2)
        self.assertEqual(decision.kind, 'duplicate')
        self.assertEqual(decision.records, ())
        self.assertEqual(len(scenario.broker.records('recognition.completed')), 1)
        record = scenario.collector.records()[-1]
        self.assertEqual((record['correlation_id'], record['outcome'], record['attempt']), (CORRELATION, 'duplicate', 2))

    def test_unconfirmed_broker_publish_records_error_without_commit(self):
        scenario = SyntheticProof()
        message = next(scenario.broker.consume('photo.stored', 'recognition'))
        broker = Mock(spec=['publish', 'commit'])
        broker.publish.return_value = False
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(scenario.worker, broker, message)
        broker.commit.assert_not_called()
        self.assertEqual(scenario.worker.jobs, {})
        self.assertEqual(scenario.collector.records()[-1]['error_category'], 'delivery')
        self.assertEqual(scenario.evaluate()[0]['operation'], 'kafka.publish')

    def test_notifications_real_local_adapter_is_unchanged_by_telemetry(self):
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root / 'services/notifications'))
        from notifications import handlers, store
        import tempfile

        event = json.loads((root / 'tests/fixtures/contracts/kafka/valid/attendance.generated.json').read_text())
        event['correlation_id'] = CORRELATION
        original = deepcopy(event)
        key, value = events.encode('attendance.generated', event)
        collector = Collector()
        telemetry = Telemetry('notifications', environment='test', sink=collector)
        with tempfile.TemporaryDirectory() as temporary:
            conn = store.connect(str(Path(temporary) / 'synthetic.db'))
            try:
                result = handlers.handle(conn, handlers.DISPATCH, key, value, partition=0, offset=0, telemetry=telemetry)
                repeat = handlers.handle(conn, handlers.DISPATCH, key, value, partition=0, offset=0, telemetry=telemetry)
                self.assertEqual((result.kind, repeat.kind), ('created', 'duplicate'))
                self.assertEqual(conn.execute('SELECT count(*) FROM requests').fetchone()[0], 1)
            finally:
                conn.close()
        self.assertEqual(event, original)
        self.assertEqual({record['correlation_id'] for record in collector.records()}, {CORRELATION})
        self.assertEqual([r['outcome'] for r in collector.records()], ['success', 'duplicate'])
        self.assertNotIn('synthetic-reviewer', json.dumps(collector.records()))
