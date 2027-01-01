"""S03-14 deterministic signals, metrics, propagation, proof and alert evaluation."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import StringIO
from contextlib import redirect_stdout
import json
import math
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

from scripts.observability.rehearsal import CORRELATION, SyntheticProof, TestClock, run
from services.observability.alerts import AlertEvaluator
from services.observability.collector import Collector
from services.observability.config import from_environment, prometheus_config, settings
from services.observability.context import Context, InvalidTelemetry, bind, current, kafka_context, reference
from services.observability.metrics import Metrics, read_snapshot
from services.observability.signals import BASE, MAX_LINE, decode
from services.observability.telemetry import JSONLineSink, QueueSink, Telemetry


class SignalsTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.stream, self.collector = TestClock(), StringIO(), Collector()
        self.telemetry = Telemetry('recognition', environment='test', sink=JSONLineSink(self.stream),
                                   clock=self.clock, make_id=self.clock.make_id)
        self.context = self.telemetry.context(CORRELATION)

    def emit(self, **kwargs):
        self.telemetry.record('recognition.processed', 'recognition.process', 'success',
                              context=self.context, **kwargs)
        return decode(self.stream.getvalue().splitlines()[-1])

    def test_structured_json_required_fields_and_utc(self):
        record = self.emit()
        self.assertEqual(set(record), BASE)
        self.assertEqual(record['timestamp'], '2027-01-15T08:00:00.000000Z')
        self.assertEqual((record['service'], record['environment'], record['severity']), ('recognition', 'test', 'INFO'))
        self.assertEqual(record['correlation_id'], CORRELATION)
        self.assertEqual(self.stream.getvalue().count('\n'), 1)

    def test_required_fields_and_extra_payload_rejected(self):
        record = self.emit()
        for key in BASE:
            invalid = dict(record)
            invalid.pop(key)
            with self.subTest(key=key), self.assertRaises(InvalidTelemetry):
                decode(json.dumps(invalid))
        for key in ('Authorization', 'token', 'password', 'photo_bytes', 'embedding', 'roster', 'signed_url', 'message', 'exception'):
            with self.subTest(key=key), self.assertRaises(InvalidTelemetry):
                self.emit(attributes={key: 'synthetic-private-content'})
        self.assertNotIn('synthetic-private-content', self.stream.getvalue())

    def test_malicious_correlation_is_never_logged(self):
        for value in ('invalid correlation', 'bad\nINFO fake', '../path', 'https://swift.invalid?q=x',
                      '', 'a' * 65, 'é', None, True, b'bytes'):
            with self.subTest(value=value), self.assertRaises(InvalidTelemetry):
                self.telemetry.context(value)
        self.assertEqual(self.stream.getvalue(), '')

    def test_malformed_and_bounded_input(self):
        for raw in (b'\xff', '{"x":1,"x":2}', 'NaN', '[]', 'x' * (MAX_LINE + 1), '\ud800',
                    '[' * 2000 + ']' * 2000):
            with self.subTest(raw=repr(raw)[:30]), self.assertRaises(InvalidTelemetry):
                decode(raw)
        record = self.emit()
        for key, value in (('timestamp', '2027-01-15T08:00:00+00:00'), ('timestamp', '2027-13-99T08:00:00Z'),
                           ('environment', []), ('event', {}), ('duration_ns', True), ('duration_ns', -1),
                           ('error_category', 'raw-exception-text'), ('severity', 'DEBUG')):
            invalid = dict(record, **{key: value})
            with self.subTest(key=key, value=value), self.assertRaises(InvalidTelemetry):
                decode(json.dumps(invalid))

    def test_clock_validation(self):
        for value in (math.nan, math.inf, -1, True, 10**400):
            self.clock.value = value
            with self.assertRaises(InvalidTelemetry):
                self.emit()
        self.assertEqual(self.stream.getvalue(), '')

    def test_sink_unavailable_counts_loss_without_exception_or_payload(self):
        self.telemetry.sink = Mock(side_effect=OSError('synthetic-private-secret'))
        self.assertFalse(self.telemetry.record('recognition.processed', 'recognition.process', 'success',
                                               context=self.context))
        rendered = self.telemetry.metrics.render()
        self.assertIn('reason="sink_unavailable"} 1', rendered)
        self.assertIn('outcome="success"} 1', rendered)
        self.assertNotIn('synthetic-private-secret', rendered)

    def test_invalid_instrumentation_is_visible_but_safe(self):
        self.assertFalse(self.telemetry.safe_record('unknown', 'recognition.process', 'success', context=self.context))
        self.assertIn('reason="invalid_signal"} 1', self.telemetry.metrics.render())
        self.assertEqual(self.stream.getvalue(), '')

    def test_central_collection_deduplicates_and_bounds_memory(self):
        self.telemetry.sink = self.collector
        self.emit_direct()
        record = self.collector.records()[0]
        self.assertFalse(self.collector(json.dumps(record)))
        with self.assertRaisesRegex(InvalidTelemetry, 'signal_identity_conflict'):
            self.collector(json.dumps(dict(record, duration_ns=123)))
        collector = Collector(1)
        collector(json.dumps(record))
        collector(json.dumps(dict(record, signal_id='another-signal')))
        self.assertEqual((len(collector.records()), collector.evicted), (1, 1))
        copy = collector.records()[0]
        copy['event'] = 'mutated'
        self.assertNotEqual(collector.records()[0]['event'], 'mutated')

    def emit_direct(self):
        self.telemetry.record('recognition.processed', 'recognition.process', 'success', context=self.context)

    def test_queue_overflow_and_sink_errors_are_counted(self):
        entered, release = threading.Event(), threading.Event()
        drops = []

        def blocked(_line):
            entered.set()
            release.wait(timeout=5)
            raise OSError('synthetic-private-secret')

        sink = QueueSink(blocked, on_drop=drops.append, capacity=1)
        try:
            sink('one')
            self.assertTrue(entered.wait(timeout=2))
            sink('two')
            sink('three')
            self.assertEqual(drops, ['queue_full'])
        finally:
            release.set()
            self.assertTrue(sink.close(timeout=3))
        self.assertEqual(drops.count('sink_unavailable'), 2)
        sink('after-close')
        self.assertEqual(drops[-1], 'sink_unavailable')

    def test_environment_configuration_synthetic_only(self):
        env = {'CIRRUS_DATA_MODE': 'synthetic', 'CIRRUS_ENV': 'test'}
        self.assertEqual(settings(env), {'environment': 'test', 'capacity': 10000, 'window_seconds': 60})
        self.assertIsNone(from_environment('auth', env))
        for key, value in (('CIRRUS_DATA_MODE', 'real'), ('CIRRUS_ENV', 'production'),
                           ('CIRRUS_TELEMETRY_CAPACITY', '0'), ('CIRRUS_TELEMETRY_CAPACITY', '10001'),
                           ('CIRRUS_ALERT_WINDOW_SECONDS', 'NaN'), ('CIRRUS_ALERT_WINDOW_SECONDS', '-1')):
            with self.subTest(key=key), self.assertRaises(InvalidTelemetry):
                settings(dict(env, **{key: value}))

    def test_collector_only_limits_do_not_configure_adapters(self):
        env = {'CIRRUS_DATA_MODE': 'synthetic', 'CIRRUS_ENV': 'test',
               'CIRRUS_OBSERVABILITY_ENABLED': 'true',
               'CIRRUS_TELEMETRY_CAPACITY': 'invalid', 'CIRRUS_ALERT_WINDOW_SECONDS': 'invalid'}
        self.assertIsNotNone(from_environment('auth', env))
        with self.assertRaises(InvalidTelemetry):
            settings(env)
        self.assertEqual(settings({**env, 'CIRRUS_TELEMETRY_CAPACITY': '1',
                                   'CIRRUS_ALERT_WINDOW_SECONDS': '5'})['window_seconds'], 5)

    def test_prometheus_template_uses_validated_loopback_environment(self):
        config = prometheus_config({'CIRRUS_DATA_MODE': 'synthetic', 'CIRRUS_METRICS_TARGET': '127.0.0.1:9465'})
        self.assertEqual(config['scrape_configs'][0]['static_configs'][0]['targets'], ['127.0.0.1:9465'])
        for target in ('0.0.0.0:9465', 'user@host:123', '127.0.0.1:0', '127.0.0.1:65536', 'bad\nvalue'):
            with self.assertRaises(InvalidTelemetry):
                prometheus_config({'CIRRUS_DATA_MODE': 'synthetic', 'CIRRUS_METRICS_TARGET': target})


class ContextTests(unittest.TestCase):
    def test_w3c_http_parent_child_and_no_baggage(self):
        parent = '00-' + '1' * 32 + '-' + '2' * 16 + '-01'
        context = Context.receive(CORRELATION, [parent])
        child = context.child()
        self.assertEqual((context.trace_id, context.parent_span_id), ('1' * 32, '2' * 16))
        self.assertEqual(child.parent_span_id, context.span_id)
        self.assertEqual(set(context.http_headers()), {'X-Correlation-ID', 'traceparent'})
        self.assertEqual(context.http_headers()['X-Correlation-ID'], CORRELATION)

    def test_bad_optional_traceparent_ignored(self):
        for parents in (['bad'], ['00-' + '0' * 32 + '-' + '2' * 16 + '-01'],
                        ['00-' + '1' * 32 + '-' + '0' * 16 + '-01'], ['bad', 'other'],
                        ['ff-' + '1' * 32 + '-' + '2' * 16 + '-01'], ['\n' * 10000]):
            context = Context.receive(CORRELATION, parents)
            self.assertIsNone(context.parent_span_id)
        self.assertEqual(Context.receive(CORRELATION).trace_id, Context.receive(CORRELATION).trace_id)

    def test_kafka_headers_and_event_identity_are_separate(self):
        parent = Context.receive(CORRELATION)
        event = {'event_id': 'independent-event-001', 'correlation_id': CORRELATION}
        before = deepcopy(event)
        received = kafka_context(event, parent.kafka_headers())
        retry = kafka_context(event, parent.kafka_headers())
        self.assertEqual(received.correlation_id, CORRELATION)
        self.assertEqual(received.trace_id, parent.trace_id)
        self.assertEqual(received.parent_span_id, parent.span_id)
        self.assertEqual(retry.trace_id, received.trace_id)
        self.assertNotEqual(retry.span_id, received.span_id)
        self.assertEqual(event, before)
        self.assertNotEqual(event['event_id'], received.correlation_id)

    def test_context_isolation_and_cleanup_on_exception(self):
        def task(index):
            context = Context.receive(f'corr-thread-{index}')
            with bind(context):
                self.assertEqual(current(), context)
            return current()

        with ThreadPoolExecutor(max_workers=4) as threads:
            self.assertEqual(list(threads.map(task, range(20))), [None] * 20)
        with self.assertRaises(RuntimeError), bind(Context.receive(CORRELATION)):
            raise RuntimeError('synthetic')
        self.assertIsNone(current())

    def test_otlp_export_has_safe_resource_and_span_fields(self):
        proof = SyntheticProof()
        proof.process()
        proof.finish()
        exported = proof.collector.otlp()
        spans = [r['scopeSpans'][0]['spans'][0] for r in exported['resourceSpans']]
        self.assertEqual(len(spans), 7)
        self.assertEqual(len({s['spanId'] for s in spans}), 7)
        self.assertTrue(all(int(s['endTimeUnixNano']) >= int(s['startTimeUnixNano']) for s in spans))
        self.assertTrue(all(s['traceId'] == spans[0]['traceId'] for s in spans))
        text = json.dumps(exported)
        self.assertNotIn('student_name', text)
        self.assertNotIn('synthetic descriptor only', text)


class MetricsTests(unittest.TestCase):
    def test_success_failure_retry_and_duplicate_counts(self):
        metrics = Metrics()
        for outcome, error in (('success', 'none'), ('failure', 'processing'), ('retry', 'dependency'), ('duplicate', 'none')):
            metrics.observe('recognition', 'recognition.process', outcome, error, 1_000_000)
        snapshot = read_snapshot(json.dumps(metrics.snapshot(1800000000)))
        self.assertEqual(sum(row[-1] for row in snapshot['operations']), 4)
        self.assertEqual(sum(row[-1] for row in snapshot['errors']), 2)
        self.assertEqual(len(snapshot['operations']), 4)

    def test_histograms_are_cumulative(self):
        metrics = Metrics()
        for duration in (1_000_000, 10_000_000):
            metrics.observe('auth', 'http', 'success', 'none', duration)
        text = metrics.render()
        self.assertIn('le="0.005"} 1', text)
        self.assertIn('le="+Inf"} 2', text)
        self.assertIn('cirrus_operation_duration_seconds_count{service="auth",operation="http"} 2', text)
        self.assertIn('} 0.011000000', text)

    def test_high_cardinality_and_sensitive_labels_rejected(self):
        metrics = Metrics()
        for args in (('student-1', 'http', 'success'), ('auth', CORRELATION, 'success'),
                     ('auth', '/students/student-1', 'success'), ('auth', 'http', 'photo-1')):
            with self.assertRaises(InvalidTelemetry):
                metrics.observe(*args, 'none', 0)
        raw = {'schema_version': 1, 'observed_at': 1800000000,
               'operations': [['auth', 'http', 'success', 1]], 'errors': [], 'student_id': 'SYN-001'}
        with self.assertRaises(InvalidTelemetry):
            read_snapshot(json.dumps(raw))
        self.assertEqual(metrics.snapshot(1)['operations'], [])

    def test_concurrent_increments_are_not_lost(self):
        metrics = Metrics()
        def observe(_):
            metrics.observe('auth', 'http', 'success', 'none', 1)
        with ThreadPoolExecutor(max_workers=8) as threads:
            list(threads.map(observe, range(400)))
        self.assertEqual(metrics.snapshot(1)['operations'], [['auth', 'http', 'success', 400]])


class ProofAndAlertTests(unittest.TestCase):
    def healthy(self):
        scenario = SyntheticProof()
        scenario.process()
        scenario.finish()
        return scenario

    def test_collision_between_distinct_event_types_cannot_prove_lifecycle(self):
        scenario = self.healthy()
        records = scenario.collector.records()
        source = next(r['event_id'] for r in records if r['event'] == 'photo.published')
        for record in records:
            if record['event'] in ('recognition.published', 'attendance.reconciled'):
                record['event_id'] = source
        collector = Collector()
        for record in records:
            collector(json.dumps(record))
        with self.assertRaisesRegex(InvalidTelemetry, 'inconsistent_event_binding'):
            collector.prove(CORRELATION)

    def test_alert_requires_new_matching_error_category(self):
        scenario = SyntheticProof()
        with self.assertRaises(RuntimeError):
            scenario.process(fail=True)
        snapshot = scenario.metrics.snapshot(scenario.clock())
        for row in snapshot['errors']:
            if row[2] == 'processing':
                row[2] = 'database'
        self.assertEqual(AlertEvaluator().evaluate(snapshot, scenario.collector.records(), now=scenario.clock()), [])

    def test_null_outcomes_rejected_at_signal_and_metric_boundaries(self):
        scenario = self.healthy()
        record = scenario.collector.records()[0]
        record['outcome'] = None
        with self.assertRaises(InvalidTelemetry):
            Collector()(json.dumps(record))
        metrics = Metrics()
        with self.assertRaises(InvalidTelemetry):
            metrics.observe('auth', 'http', None, 'none', 0)
        snapshot = metrics.snapshot(1)
        snapshot['operations'] = [['auth', 'http', None, 1]]
        with self.assertRaises(InvalidTelemetry):
            read_snapshot(json.dumps(snapshot))
        self.assertNotIn('None', metrics.render())

    def test_full_executable_success_error_deduplication_and_recovery(self):
        healthy, failure, report = run()
        self.assertTrue(report['correlation_proof']['verified'])
        self.assertEqual((report['correlation_proof']['present_count'], report['correlation_proof']['absent_count']), (4, 2))
        self.assertEqual(report['firing'][0]['service'], 'recognition')
        self.assertEqual(report['firing'][0]['severity'], 'critical')
        self.assertEqual(report['firing'][0]['error_category'], 'processing')
        self.assertEqual(report['firing'][0]['correlation_id'], CORRELATION)
        self.assertEqual(report['repeat_evaluation_changes'], [])
        self.assertEqual(report['recovery'][0]['state'], 'resolved')
        self.assertEqual(len(healthy.broker.records('recognition.completed')), 1)
        self.assertEqual(len(failure.broker.records('recognition.completed')), 1)
        self.assertNotIn('synthetic-private-exception-body', json.dumps(report) + '\n'.join(failure.lines))

    def test_unreviewed_or_unauthorized_cannot_finalize_with_telemetry(self):
        for kwargs in ({'review': False}, {'authorized': False}):
            scenario = SyntheticProof()
            scenario.process()
            from attendance_adapter import AcceptanceError
            with self.assertRaises(AcceptanceError):
                scenario.finish(**kwargs)
            self.assertIsNone(scenario.domain.final_rows)
            self.assertNotIn('attendance.finalized', [r['event'] for r in scenario.collector.records()])
            with self.assertRaises(InvalidTelemetry):
                scenario.collector.prove(CORRELATION)

    def test_missing_mismatched_and_out_of_order_evidence_fails(self):
        healthy = self.healthy()
        records = healthy.collector.records()
        variants = []
        variants.append(records[:-1])
        for field, value in (('correlation_id', 'wrong-correlation'), ('photo_ref', reference('photo', 'other')),
                             ('session_ref', reference('session', 'other')), ('result_ref', reference('result', 'other')),
                             ('event_id', 'wrong-event'), ('timestamp', '2020-01-01T00:00:00Z')):
            changed = deepcopy(records)
            changed[4][field] = value
            variants.append(changed)
        changed = deepcopy(records)
        changed[-1]['review_ref'] = reference('review', 'wrong')
        variants.append(changed)
        for variant in variants:
            collector = Collector()
            for record in variant:
                collector(json.dumps(record))
            with self.subTest(variant=variants.index(variant)), self.assertRaises(InvalidTelemetry):
                collector.prove(CORRELATION)

    def test_error_requires_logs_and_metric_and_does_not_make_attendance(self):
        scenario = SyntheticProof()
        with self.assertRaises(RuntimeError):
            scenario.process(fail=True)
        self.assertIsNone(scenario.domain.final_rows)
        self.assertEqual(scenario.broker.records('recognition.completed'), [])
        empty = Metrics().snapshot(scenario.clock())
        self.assertEqual(AlertEvaluator().evaluate(empty, scenario.collector.records(), now=scenario.clock()), [])
        self.assertEqual(AlertEvaluator().evaluate(scenario.metrics.snapshot(scenario.clock()), [], now=scenario.clock()), [])
        self.assertEqual(len(scenario.evaluate()), 1)

    def test_retry_keeps_correlation_without_alert_storm(self):
        scenario = SyntheticProof()
        for index in range(3):
            with self.assertRaises(RuntimeError):
                scenario.process(fail=True)
            changes = scenario.evaluate()
            self.assertEqual(len(changes), 1 if index == 0 else 0)
        self.assertEqual(len(scenario.alerts.active), 1)
        errors = [r for r in scenario.collector.records() if r['outcome'] == 'failure']
        self.assertEqual({r['correlation_id'] for r in errors}, {CORRELATION})

    def test_quiet_window_recovery_and_stale_metrics(self):
        scenario = SyntheticProof()
        with self.assertRaises(RuntimeError):
            scenario.process(fail=True)
        self.assertEqual(scenario.evaluate()[0]['state'], 'firing')
        old = scenario.metrics.snapshot(scenario.clock())
        scenario.clock.value += 61
        self.assertEqual(scenario.evaluate()[0]['reason'], 'quiet_window')
        with self.assertRaisesRegex(InvalidTelemetry, 'stale_metric_snapshot'):
            scenario.alerts.evaluate(old, scenario.collector.records(), now=scenario.clock())

    def test_counter_reset_can_trigger_a_new_incident(self):
        scenario = SyntheticProof()
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                scenario.process(fail=True)
        self.assertEqual(scenario.evaluate()[0]['state'], 'firing')
        scenario.clock.value += 61
        self.assertEqual(scenario.evaluate()[0]['state'], 'resolved')
        scenario.metrics = Metrics()
        scenario.recognition.metrics = scenario.metrics
        scenario.attendance.metrics = scenario.metrics
        with self.assertRaises(RuntimeError):
            scenario.process(fail=True)
        self.assertEqual(scenario.evaluate()[0]['state'], 'firing')

    def test_rejected_client_request_does_not_raise_critical_alert(self):
        clock, collector = TestClock(), Collector()
        metrics = Metrics()
        telemetry = Telemetry('auth', environment='test', sink=collector, clock=clock, metrics=metrics)
        telemetry.record('http.request', 'http', 'rejected', context=telemetry.context(CORRELATION),
                          error_category='authorization', attributes={'http_status': 401})
        self.assertEqual(AlertEvaluator().evaluate(metrics.snapshot(clock()), collector.records(), now=clock()), [])

    def test_replayed_signals_do_not_duplicate_correlation_history(self):
        scenario = self.healthy()
        original = scenario.collector.records()
        for record in original:
            self.assertFalse(scenario.collector(json.dumps(record)))
        self.assertEqual(scenario.collector.records(), original)
        self.assertTrue(scenario.collector.prove(CORRELATION)['verified'])

    def test_recorded_fixture_logs_and_metrics_replay_through_real_checks(self):
        from services.observability.__main__ import main
        root = Path(__file__).resolve().parents[1] / 'docs/evidence/sprint-3'
        for prefix, correlation in (('healthy', True), ('error', False)):
            output = StringIO()
            args = ['--logs', str(root / f'S03-14-{prefix}.jsonl'),
                    '--metrics', str(root / f'S03-14-{prefix}.metrics.json')]
            if correlation:
                args += ['--correlation', CORRELATION]
            with patch.dict(os.environ, CIRRUS_DATA_MODE='synthetic', CIRRUS_ENV='test'), redirect_stdout(output):
                self.assertEqual(main(args), 0)
            result = json.loads(output.getvalue())
            if correlation:
                self.assertTrue(result['correlation_proof']['verified'])
                self.assertEqual(result['alert_changes'], [])
            else:
                self.assertIsNone(result['correlation_proof'])
                self.assertEqual(result['alert_changes'][0]['state'], 'firing')
                self.assertEqual(result['alert_changes'][0]['severity'], 'critical')

    def test_otlp_unsampled_context_not_exported(self):
        collector = Collector()
        telemetry = Telemetry('auth', environment='test', sink=collector)
        context = Context.receive(CORRELATION, ['00-' + '1' * 32 + '-' + '2' * 16 + '-00'])
        telemetry.record('http.request', 'http', 'success', context=context)
        self.assertEqual(len(collector.records()), 1)
        self.assertEqual(collector.otlp(), {'resourceSpans': []})
