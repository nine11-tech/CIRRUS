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
        # students records its span after it has written its response, so auth can answer
        # before that record arrives: requests through students also wait for it.
        self.students_observed = threading.Event()
        def sink(line):
            self.collector(line)
            service = json.loads(line)['service']
            if service == 'auth':
                self.observed.set()
            elif service == 'students':
                self.students_observed.set()
        self.auth_telemetry.sink = self.students_telemetry.sink = sink
        self.auth_telemetry.metrics, self.students_telemetry.metrics = Metrics(), Metrics()
        self.db.reset_mock()

    def request(self, path='/api/v1/auth/me', *, correlation=CORRELATION, extra=None, students=False):
        headers = {'Authorization': 'Bearer ' + demo_credential('teacher'), 'X-Correlation-ID': correlation}
        headers.update(extra or {})
        with closing(HTTPConnection(*self.auth.server_address, timeout=3)) as client:
            client.request('GET', path, headers=headers)
            response = client.getresponse()
            result = response.status, dict(response.headers), json.loads(response.read())
        self.assertTrue(self.observed.wait(timeout=2), 'HTTP telemetry did not reach the sink')
        if students:
            self.assertTrue(self.students_observed.wait(timeout=2), 'students telemetry did not reach the sink')
        return result

    def test_public_http_starts_new_trace_at_each_untrusted_boundary(self):
        parent = '00-' + '1' * 32 + '-' + '2' * 16 + '-01'
        status, headers, payload = self.request('/api/v1/students/modules', extra={'traceparent': parent},
                                                students=True)
        self.assertEqual(status, 200)
        self.assertEqual(headers['X-Correlation-ID'], CORRELATION)
        self.assertEqual(payload, {'items': [{'module_id': MODULE, 'module_name': 'Synthetic Module'}]})
        records = {record['service']: record for record in self.collector.records()}
        self.assertEqual(set(records), {'auth', 'students'})
        self.assertEqual(records['auth']['correlation_id'], records['students']['correlation_id'])
        for record in records.values():
            self.assertNotEqual(record['trace_id'], '1' * 32)
            self.assertIsNone(record['parent_span_id'])
        self.assertNotEqual(records['auth']['trace_id'], records['students']['trace_id'])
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

    def test_untrusted_traceparent_on_unauthorized_request(self):
        parent = '00-' + 'a' * 32 + '-' + 'b' * 16 + '-01'
        status, headers, _ = self.request(extra={'Authorization': 'Bearer invalid', 'traceparent': parent})
        self.assertEqual(status, 401)
        record = self.collector.records()[0]
        self.assertNotEqual(record['trace_id'], 'a' * 32)
        self.assertIsNone(record['parent_span_id'])
        self.assertNotIn('a' * 32, headers['traceparent'])

    def test_missing_and_invalid_public_traceparents_start_new_traces(self):
        for extra in ({}, {'traceparent': 'invalid-private-header'}):
            with self.subTest(extra=extra):
                self.collector = Collector()
                self.observed.clear()
                status, headers, _ = self.request(extra=extra)
                self.assertEqual(status, 200)
                record = self.collector.records()[0]
                self.assertIsNone(record['parent_span_id'])
                self.assertNotIn('invalid-private-header', headers['traceparent'])

    def test_database_sqlstate_remains_sanitized_with_telemetry(self):
        error = RuntimeError('synthetic-secret-sql')
        error.sqlstate = '40P01'
        self.db.execute.side_effect = error
        try:
            with self.assertLogs('services.students.http', level='ERROR') as logs:
                status, _, _ = self.request('/api/v1/students/modules', students=True)
            self.assertEqual(status, 503)
            self.assertIn('40P01', str(logs.output))
            self.assertNotIn('synthetic-secret-sql', str(logs.output))
            student = next(r for r in self.collector.records() if r['service'] == 'students')
            self.assertEqual(student['error_category'], 'database')
        finally:
            self.db.execute.side_effect = None

    def test_database_diagnostics_and_dependency_are_sanitized(self):
        for state, category in (('23505', 'database'), ('invalid private detail', 'database'),
                                (None, 'database'), ('unrelated', 'dependency')):
            with self.subTest(state=state):
                self.collector = Collector()
                self.observed.clear()
                self.students_observed.clear()
                error = RuntimeError('private exception body')
                if state != 'unrelated':
                    error.sqlstate = state
                self.db.execute.side_effect = error
                try:
                    status, _, _ = self.request('/api/v1/students/modules', students=True)
                    self.assertEqual(status, 503)
                    record = next(r for r in self.collector.records() if r['service'] == 'students')
                    self.assertEqual(record['error_category'], category)
                    self.assertNotIn('private', json.dumps(self.collector.records()))
                finally:
                    self.db.execute.side_effect = None

    def test_duplicate_public_trace_headers_are_not_trusted(self):
        parent = '00-' + 'a' * 32 + '-' + 'b' * 16 + '-01'
        with closing(HTTPConnection(*self.auth.server_address, timeout=3)) as client:
            client.putrequest('GET', '/api/v1/auth/me')
            client.putheader('Authorization', 'Bearer ' + demo_credential('teacher'))
            client.putheader('X-Correlation-ID', CORRELATION)
            client.putheader('traceparent', parent)
            client.putheader('traceparent', parent)
            client.endheaders()
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
        self.assertTrue(self.observed.wait(timeout=2))
        record = self.collector.records()[0]
        self.assertNotEqual(record['trace_id'], 'a' * 32)
        self.assertIsNone(record['parent_span_id'])

    def test_database_failures_preserve_status_without_telemetry(self):
        @contextmanager
        def connect():
            yield self.db
        server = students_server(('127.0.0.1', 0), connect, self.validator, project_id=PROJECT)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for state in ('40P01', '23505', 'invalid private detail', None, 'unrelated'):
                with self.subTest(state=state):
                    error = RuntimeError('private exception body')
                    if state != 'unrelated':
                        error.sqlstate = state
                    self.db.execute.side_effect = error
                    with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                        client.request('GET', '/api/v1/students/modules', headers={
                            'Authorization': 'Bearer ' + demo_credential('teacher'),
                            'X-Correlation-ID': CORRELATION})
                        response = client.getresponse()
                        body = response.read().decode()
                        self.assertEqual(response.status, 503)
                        self.assertNotIn('private', body)
        finally:
            self.db.execute.side_effect = None
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_http_clock_and_drop_failure_does_not_change_authorization(self):
        from unittest.mock import patch
        self.observed.set()
        with patch.object(self.auth_telemetry, 'monotonic', side_effect=RuntimeError('clock')):
            with patch.object(self.auth_telemetry.metrics, 'dropped', side_effect=RuntimeError('drop')):
                status, _, _ = self.request(extra={'Authorization': 'Bearer invalid'})
        self.assertEqual(status, 401)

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
    def test_safe_record_survives_unavailable_service_and_drop_accounting(self):
        from services.observability.telemetry import safe_record
        class Broken:
            @property
            def service(self):
                raise RuntimeError('service metadata unavailable')
            def safe_record(self, *args, **kwargs):
                raise RuntimeError('telemetry unavailable')
        self.assertFalse(safe_record(Broken(), 'ignored'))

    def test_header_serialization_failure_does_not_block_publication(self):
        from unittest.mock import patch
        from services.observability.context import Context
        scenario = SyntheticProof()
        message = next(scenario.broker.consume('photo.stored', 'recognition'))
        broker = Mock(spec=['publish', 'publish_with_headers', 'commit'])
        broker.publish.return_value = True
        with patch.object(Context, 'kafka_headers', side_effect=RuntimeError('telemetry failure')):
            decision = process_message(scenario.worker, broker, message)
        self.assertTrue(decision.records)
        broker.publish.assert_called_once()
        broker.publish_with_headers.assert_not_called()
        broker.commit.assert_called_once_with(message)

    def test_storage_authentication_error_is_authorization_and_never_committed(self):
        from infrastructure.swift.errors import ServiceAuthenticationRequired
        scenario = SyntheticProof()
        scenario.worker.storage.fetch = Mock(side_effect=ServiceAuthenticationRequired('private detail'))
        message = next(scenario.broker.consume('photo.stored', 'recognition'))
        broker = Mock(spec=['publish', 'commit'])
        with self.assertRaises(ServiceAuthenticationRequired):
            process_message(scenario.worker, broker, message)
        broker.publish.assert_not_called()
        broker.commit.assert_not_called()
        self.assertEqual(scenario.collector.records()[-1]['error_category'], 'authorization')
        self.assertNotIn('private detail', json.dumps(scenario.collector.records()))

    def test_rejected_storage_and_isolated_model_failures_keep_distinct_categories(self):
        for kind, category in (('authorization', 'authorization'), ('storage', 'dependency'),
                               ('model', 'processing')):
            with self.subTest(kind=kind):
                scenario = SyntheticProof()
                if kind == 'authorization':
                    scenario.worker.storage.fetch = Mock(side_effect=PermissionError('private detail'))
                elif kind == 'storage':
                    scenario.worker.storage.fetch = Mock(side_effect=OSError('private detail'))
                else:
                    scenario.worker.isolate_inference_errors = True
                    scenario.worker.recognize = Mock(side_effect=RuntimeError('private detail'))
                message = next(scenario.broker.consume('photo.stored', 'recognition'))
                broker = Mock(spec=['publish', 'commit'])
                broker.publish.return_value = True
                decision = process_message(scenario.worker, broker, message)
                self.assertEqual(decision.failure_code, 'dependency_unavailable')
                self.assertEqual(scenario.collector.records()[-1]['error_category'], category)
                self.assertNotIn('private detail', json.dumps(scenario.collector.records()))
                broker.publish.assert_called_once()
                broker.commit.assert_called_once_with(message)

    def test_failed_telemetry_and_drop_counter_cannot_block_publish_or_commit(self):
        scenario = SyntheticProof()
        broken = Mock()
        broken.context.side_effect = RuntimeError('synthetic-context-failure')
        broken.make_id.side_effect = RuntimeError('synthetic-id-failure')
        broken.safe_record.side_effect = RuntimeError('synthetic-record-failure')
        broken.metrics.dropped.side_effect = RuntimeError('synthetic-drop-failure')
        scenario.worker.telemetry = broken
        message = next(scenario.broker.consume('photo.stored', 'recognition'))
        broker = Mock(spec=['publish', 'commit'])
        broker.publish.return_value = True
        decision = process_message(scenario.worker, broker, message)
        self.assertTrue(decision.records)
        broker.publish.assert_called_once()
        broker.commit.assert_called_once_with(message)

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
        options = {'make_id': lambda: 'synthetic-independent-event', 'now': lambda: '2027-01-15T08:00:00Z',
                   'decoder': lambda content: content}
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

    def test_notifications_telemetry_failures_preserve_receipt_and_replay(self):
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root / 'services/notifications'))
        from notifications import handlers, store
        import tempfile
        event = json.loads((root / 'tests/fixtures/contracts/kafka/valid/attendance.generated.json').read_text())
        key, value = events.encode('attendance.generated', event)
        broken = Mock()
        broken.make_id.side_effect = RuntimeError('context')
        broken.metrics.dropped.side_effect = RuntimeError('drop')
        broken.safe_record.side_effect = RuntimeError('record')
        with tempfile.TemporaryDirectory() as temporary:
            conn = store.connect(str(Path(temporary) / 'synthetic.db'))
            try:
                first = handlers.handle(conn, handlers.DISPATCH, key, value, partition=0, offset=0, telemetry=broken)
                second = handlers.handle(conn, handlers.DISPATCH, key, value, partition=0, offset=0, telemetry=broken)
                self.assertEqual((first.kind, second.kind), ('created', 'duplicate'))
                self.assertEqual(conn.execute('SELECT count(*) FROM requests').fetchone()[0], 1)
            finally:
                conn.close()
