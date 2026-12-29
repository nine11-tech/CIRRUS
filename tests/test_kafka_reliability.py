"""S03-05 Kafka reliability check, offline: the same replay as `make kafka-reliability-check`,
on an in-memory Kafka, with the default retry policy and the waits recorded, not slept."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('kafka_reliability', ROOT / 'tests/integration/kafka_reliability.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
events, retry = check.events, check.retry


def replay(**options):
    kafka = check.FakeKafka()
    waits = []
    problems = check.replay(kafka, 'fake:9092', kafka, sleep=waits.append, rand=lambda: 0.5, idle_seconds=0,
                            log=lambda line: None, **options)
    return kafka, problems, waits


class ReliabilityCheckTests(unittest.TestCase):
    def test_the_replay_passes(self):
        kafka, problems, waits = replay()
        self.assertEqual(problems, [])
        # Notifications: 1, 5 (flaky) then 1, 5, 25 (down). Recognition the same, in partition order.
        self.assertEqual(waits[:5], [1.0, 5.0, 1.0, 5.0, 25.0])
        self.assertEqual(sorted(waits[5:]), [1.0, 1.0, 5.0, 5.0, 25.0])

    def test_each_poison_record_is_in_its_dlq_once_with_a_trace(self):
        kafka, _, _ = replay()
        # A notifications conflict stays in quarantine (no v1 DLQ code); the recognition worker
        # reports a same-photo conflict as schema_invalid, as before S03-05.
        expected = {check.DISPATCH_DLQ: ['dependency_unavailable', 'malformed', 'schema_invalid'],
                    check.PHOTO_DLQ: ['dependency_unavailable', 'malformed', 'schema_invalid', 'schema_invalid']}
        for topic, codes in expected.items():
            with self.subTest(topic=topic):
                failed = [json.loads(value) for _, value in kafka.records(topic)]
                self.assertEqual(sorted(f['payload']['failure_code'] for f in failed), codes)
                coordinates = [(f['payload']['source_partition'], f['payload']['source_offset']) for f in failed]
                self.assertEqual(len(set(coordinates)), len(codes))
                for f in failed:
                    events.contracts.validate_producer_event('delivery.failed', f)
                    expected = 4 if f['payload']['failure_code'] == 'dependency_unavailable' else 1
                    self.assertEqual(f['payload']['attempt'], expected)

    def test_the_replay_notices_a_poison_record_sent_twice(self):
        original = check.store.dead_letter

        def forgetful(conn, consumer, letter, now):  # As before S03-05: no memory of sent letters.
            stored = original(conn, consumer, letter, now)
            return check.store.DeadLetter(*[getattr(stored, f) for f in
                                            ('source_topic', 'source_partition', 'source_offset', 'dlq_topic',
                                             'failure_code', 'value')], sent=False)
        check.store.dead_letter = forgetful
        try:
            _, problems, _ = replay()
        finally:
            check.store.dead_letter = original
        self.assertTrue(any('more than once' in p for p in problems), problems)

    def test_the_replay_notices_missing_retries(self):
        _, problems, _ = replay(policy=retry.NO_RETRY)
        self.assertTrue(any('outcomes' in p for p in problems), problems)
        self.assertTrue(any('backoff waits' in p for p in problems), problems)

    def test_topics_with_records_are_refused(self):
        kafka = check.FakeKafka()
        kafka.append(check.SOURCE, b'synthetic-session', b'{}')
        self.assertEqual(check.replay(kafka, 'fake:9092', kafka, log=lambda line: None),
                         ['attendance.generated already holds records; use a fresh broker'])

    def test_bootstrap_requires_the_synthetic_records_flag(self):
        with self.assertRaises(SystemExit) as raised, \
                mock.patch('sys.stderr'):
            check.main(['--bootstrap', 'localhost:9092'])
        self.assertEqual(raised.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
