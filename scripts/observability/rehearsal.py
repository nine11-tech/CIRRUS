"""S03-14 executable synthetic proof. No live HTTP/Swift/Kafka/Keystone deployment.

Reuses LocalSwiftAdapter, RecognitionWorker, FakeBroker and the unchanged S01-02
AttendanceAdapter. Inference and human review input are explicit synthetic fixtures.
"""
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from attendance_adapter import AttendanceAdapter  # noqa: E402
from infrastructure.swift.local_adapter import LocalSwiftAdapter  # noqa: E402
from scripts.kafka import events  # noqa: E402
from services.observability.alerts import AlertEvaluator  # noqa: E402
from services.observability.collector import Collector  # noqa: E402
from services.observability.context import kafka_context, reference  # noqa: E402
from services.observability.metrics import Metrics, read_snapshot  # noqa: E402
from services.observability.signals import utc  # noqa: E402
from services.observability.telemetry import Telemetry  # noqa: E402
from services.recognition.worker import RecognitionWorker, process_message  # noqa: E402
from tests.integration.storage_kafka_ai import FakeBroker  # noqa: E402


CORRELATION = 'corr-s03-14-001'


class TestClock:
    def __init__(self):
        self.value, self.sequence, self.nanos = 1_800_000_000.0, 0, 0

    def __call__(self):
        return self.value

    def tick(self):
        self.value += 0.01

    def make_id(self):
        self.sequence += 1
        return f'{self.sequence:032x}'

    def monotonic(self):
        self.nanos += 1000
        return self.nanos


def fixture(path):
    return json.loads((ROOT / 'tests/fixtures' / path).read_text(encoding='utf-8'))


class SyntheticProof:
    def __init__(self, *, sink=None):
        self.clock, self.collector, self.metrics = TestClock(), Collector(), Metrics()
        self.lines = []

        def collect(line):
            self.lines.append(line)
            self.collector(line)
            if sink is not None:
                sink(line)

        def telemetry(service):
            return Telemetry(service, environment='test', sink=collect, metrics=self.metrics,
                             clock=self.clock, monotonic=self.clock.monotonic, make_id=self.clock.make_id)

        self.attendance, self.recognition = telemetry('attendance'), telemetry('recognition')
        self.alerts = AlertEvaluator()
        self.storage = LocalSwiftAdapter(clock=self.clock)
        self.photo = fixture('contracts/kafka/valid/photo.stored.json')
        self.photo['correlation_id'] = CORRELATION
        self.photo['occurred_at'] = utc(self.clock())
        stored = self.storage.upload(container='synthetic-private', object_id='synthetic-photo',
                                     content=b'synthetic descriptor only', actor='synthetic-uploader',
                                     readers=('recognition-worker',), retention_seconds=3600)
        self.photo['payload']['object_ref']['etag'] = stored.etag

        class StorageAccess:
            def resolve(_self, ref):
                if ref != {key: getattr(stored, key) for key in ('container', 'object_id', 'etag')}:
                    raise ValueError('synthetic_binding_mismatch')
                return stored

            def fetch(_self, ref, *, actor):
                return self.storage.fetch(ref, actor=actor)

        self.worker = RecognitionWorker(StorageAccess(), lambda _: 'completed',
                                        now=lambda: utc(self.clock()), make_id=self.clock.make_id,
                                        decoder=lambda content: content, telemetry=self.recognition)

        class Broker(FakeBroker):
            def publish(_self, records):
                return _self.send(records) == list(range(len(records)))

            def publish_with_headers(_self, records, headers):
                _self.last_headers = headers
                return _self.publish(records)

        self.broker = Broker()
        self.context = self.attendance.context(CORRELATION)
        self.binding = {'photo_ref': reference('photo', self.photo['payload']['photo_id']),
                        'session_ref': reference('session', self.photo['payload']['session_id'])}
        self.clock.tick()
        self.attendance.record('photo.stored', 'photo.store', 'success', context=self.context,
                               attributes=dict(self.binding, object_ref=reference('object', stored.object_id)))
        key, value = events.encode('photo.stored', self.photo)
        if self.broker.send([('photo.stored', key, value)]) != [0]:
            raise AssertionError('synthetic_publish_not_confirmed')
        self.context = self.context.child(make_id=self.clock.make_id)
        self.clock.tick()
        self.attendance.record('photo.published', 'kafka.publish', 'success', context=self.context,
                               attributes=dict(self.binding, event_id=self.photo['event_id']))
        self.domain = AttendanceAdapter(fixture('attendance/official-roster.json'))
        self.result = None
        self.processing_attempt = 0

    def process(self, *, fail=False):
        def recognize(_content):
            if fail:
                raise RuntimeError('synthetic-private-exception-body')
            return 'completed'

        self.worker.recognize = recognize
        message = next(self.broker.consume('photo.stored', 'recognition'))
        carrier = SimpleNamespace(key=message.key, value=message.value, topic=message.topic,
                                  partition=message.partition, offset=message.offset, error=message.error,
                                  headers=self.context.kafka_headers)
        self.clock.tick()
        self.processing_attempt += 1
        decision = process_message(self.worker, self.broker, carrier, attempt=self.processing_attempt)
        self.result = json.loads(decision.records[0][2])
        events.contracts.validate_consumer_event('recognition.completed', self.result)
        self.context = kafka_context(self.result, self.broker.last_headers, make_id=self.clock.make_id)
        self.binding['result_ref'] = reference('result', self.result['payload']['result_id'])
        local = fixture('attendance/recognition-cases.json')['reviewed-example']
        local.update(event_id=self.result['payload']['result_id'], outcome=self.result['payload']['outcome'])
        self.domain.receive(local)
        self.domain.draft()
        self.clock.tick()
        self.attendance.record('attendance.reconciled', 'attendance.reconcile', 'success', context=self.context,
                               attributes=dict(self.binding, event_id=self.result['event_id']))

    def finish(self, *, review=True, authorized=True):
        document = fixture('attendance/review-decisions.json') if review else None
        if document:
            document['recognition_event_id'] = self.result['payload']['result_id']
        self.domain.finalize(document, authorized=authorized)
        # This preserved adapter performs human review + finalization together.
        # Observe them only after its real permission/completeness gate succeeds.
        present = sum(row['status'] == 'P' for row in self.domain.final_rows)
        absent = sum(row['status'] == 'A' for row in self.domain.final_rows)
        associations = dict(self.binding, review_ref=reference('review', 'synthetic-review'),
                            present_count=present, absent_count=absent)
        self.context = self.context.child(make_id=self.clock.make_id)
        self.clock.tick()
        self.attendance.record('attendance.reviewed', 'attendance.review', 'success', context=self.context,
                               attributes=associations)
        self.context = self.context.child(make_id=self.clock.make_id)
        self.clock.tick()
        self.attendance.record('attendance.finalized', 'attendance.finalize', 'success', context=self.context,
                               attributes=dict(associations, finalization_ref=reference('finalization', 'synthetic-finalization')))
        return self.collector.prove(CORRELATION)

    def evaluate(self):
        # Round-trip the actual metric snapshot and JSON log collection, not a
        # fabricated expected alert or a static rule text assertion.
        metrics = read_snapshot(json.dumps(self.metrics.snapshot(self.clock())))
        return self.alerts.evaluate(metrics, self.collector.records(), now=self.clock())


def run():
    proof = SyntheticProof()
    proof.process()
    success = proof.finish()
    if proof.evaluate():
        raise AssertionError('unexpected_healthy_alert')
    failure = SyntheticProof()
    for _ in range(2):
        try:
            failure.process(fail=True)
        except RuntimeError:
            pass
        else:
            raise AssertionError('injected_error_not_exercised')
    fired = failure.evaluate()
    duplicate = failure.evaluate()
    failure.firing_lines = list(failure.lines)
    failure.firing_metrics = failure.metrics.snapshot(failure.clock())
    failure.process()
    resolved = failure.evaluate()
    failure.finish()
    if (len(fired) != 1 or fired[0]['state'] != 'firing' or fired[0]['service'] != 'recognition'
            or fired[0]['severity'] != 'critical' or duplicate or len(resolved) != 1 or resolved[0]['state'] != 'resolved'):
        raise AssertionError('alert_evaluation_failed')
    return proof, failure, {'mode': 'synthetic', 'correlation_proof': success,
                            'injected_error': 'recognition.processing', 'firing': fired,
                            'repeat_evaluation_changes': duplicate, 'recovery': resolved}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, help='Optional directory for synthetic JSONL/metrics/OTLP artifacts')
    args = parser.parse_args(argv)
    proof, failure, report = run()
    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for name, scenario in (('healthy', proof), ('failure', failure)):
            (args.output_dir / (name + '.jsonl')).write_text('\n'.join(scenario.lines) + '\n', encoding='utf-8')
            (args.output_dir / (name + '.metrics.json')).write_text(json.dumps(scenario.metrics.snapshot(scenario.clock()), indent=2) + '\n')
            (args.output_dir / (name + '.prom')).write_text(scenario.metrics.render())
            (args.output_dir / (name + '.otlp.json')).write_text(json.dumps(scenario.collector.otlp(), indent=2) + '\n')
        (args.output_dir / 'failure-active.jsonl').write_text('\n'.join(failure.firing_lines) + '\n')
        (args.output_dir / 'failure-active.metrics.json').write_text(json.dumps(failure.firing_metrics, indent=2) + '\n')
        (args.output_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
