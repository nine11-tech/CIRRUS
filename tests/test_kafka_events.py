"""S02-11 topic catalogue and consumer-side record check, offline (no broker).

The same check runs against a real broker in `make kafka-check` (scripts/kafka/broker_check.py).
"""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/contracts/kafka'
sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import events  # noqa: E402

spec = importlib.util.spec_from_file_location('broker_check', ROOT / 'scripts/kafka/broker_check.py')
broker_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker_check)

TOPICS = ('photo.stored', 'recognition.completed', 'attendance.generated', 'notification.requested')
FIXED = {'now': lambda: '2026-01-01T10:02:00Z', 'make_id': lambda: 'generated-id'}


def fixture_bytes(path):
    return (FIXTURES / path).read_bytes()


def fixture(path):
    return json.loads(fixture_bytes(path))


def check(topic, value, key=None, **extra):
    if key is None and isinstance(value, dict):
        key = value['payload'][events.topic_entry(topic)['key']].encode()
    if isinstance(value, dict):
        value = events.compact(value)
    return events.check_record(topic, key, value, partition=2, offset=41, **FIXED, **extra)


class CatalogueTests(unittest.TestCase):
    def mutated(self, change):
        data = deepcopy(events.catalogue())
        change(data)
        return events.catalogue_problems(data)

    def test_catalogue_matches_the_contracts(self):
        self.assertEqual(events.catalogue_problems(), [])
        self.assertEqual({t['name'] for t in events.catalogue()['topics']}, set(TOPICS))

    def test_every_topic_and_dlq_is_created(self):
        names = [name for name, _ in events.topic_specs()]
        self.assertEqual(len(names), 8)
        self.assertEqual(names[4:], [f'{t}.{events.dlq_consumers()[t]}.dlq' for t in TOPICS])

    def test_photo_stored_keeps_the_six_partition_proposal(self):
        self.assertEqual(events.topic_entry('photo.stored')['partitions'], 6)

    def test_each_wrong_value_is_reported(self):
        def topic(name):
            return lambda data: next(t for t in data['topics'] if t['name'] == name)
        cases = {
            'key': lambda d: topic('photo.stored')(d).update(key='session_id'),
            'consumer group': lambda d: topic('attendance.generated')(d).update(consumer_group='attendance'),
            'DLQ': lambda d: topic('notification.requested')(d).update(dlq='notification.requested.dlq'),
            'business topics': lambda d: d['topics'].pop(),
            'extra': lambda d: d['topics'].append(dict(d['topics'][0], name='photo.deleted')),
            'partitions': lambda d: topic('recognition.completed')(d).update(partitions=0),
            'boolean partitions': lambda d: topic('recognition.completed')(d).update(partitions=True),
            'text partitions': lambda d: topic('recognition.completed')(d).update(partitions='3'),
            'dlq_partitions': lambda d: d.update(dlq_partitions=0),
            'replication_factor': lambda d: d.update(replication_factor=0),
            'strings': lambda d: d['config'].update({'retention.ms': 604800000}),
            'min.insync.replicas': lambda d: d['config'].update({'min.insync.replicas': '2'}),
            'not a number': lambda d: d['config'].update({'min.insync.replicas': 'one'}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertTrue(self.mutated(change))

    def test_topic_settings_are_required_and_bounded(self):
        # Each setting is compared with the broker, so one left out could drift unnoticed.
        def setting(name, value):
            return lambda d: d['config'].update({name: value})
        cases = {
            'retention.ms missing': (lambda d: d['config'].pop('retention.ms'), 'must set exactly'),
            'min.insync.replicas missing': (lambda d: d['config'].pop('min.insync.replicas'), 'must set exactly'),
            'cleanup.policy missing': (lambda d: d['config'].pop('cleanup.policy'), 'must set exactly'),
            'unknown setting': (setting('segment.ms', '1000'), 'must set exactly'),
            'config not a mapping': (lambda d: d.update(config=['retention.ms']), 'config must map'),
            'config missing': (lambda d: d.pop('config'), 'config must map'),
            'retention -2': (setting('retention.ms', '-2'), 'retention.ms'),
            'retention -1 (forever)': (setting('retention.ms', '-1'), 'retention.ms'),
            'retention 0': (setting('retention.ms', '0'), 'retention.ms'),
            'retention under a minute': (setting('retention.ms', '59999'), 'retention.ms'),
            'retention over a year': (setting('retention.ms', '31536000001'), 'retention.ms'),
            'retention leading zero': (setting('retention.ms', '0604800000'), 'retention.ms'),
            'retention not a number': (setting('retention.ms', '7d'), 'retention.ms'),
            'retention with spaces': (setting('retention.ms', ' 604800000'), 'retention.ms'),
            'compaction': (setting('cleanup.policy', 'compact'), 'cleanup.policy'),
            'min.insync.replicas 0': (setting('min.insync.replicas', '0'), 'min.insync.replicas'),
            'min.insync.replicas leading zero': (setting('min.insync.replicas', '01'), 'min.insync.replicas'),
            # int() refuses more than 4,300 digits; these must be diagnostics, not ValueError.
            'retention 4,301 digits': (setting('retention.ms', '9' * 4301), 'retention.ms'),
            'retention one digit too long': (setting('retention.ms', '100000000000'), 'retention.ms'),
            'min.insync.replicas 4,301 digits': (setting('min.insync.replicas', '9' * 4301),
                                                 'min.insync.replicas'),
        }
        for name, (change, message) in cases.items():
            with self.subTest(name):
                problems = self.mutated(change)
                self.assertTrue(any(message in problem for problem in problems), problems)
        for retention in ('60000', '604800000', '31536000000'):
            with self.subTest(retention=retention):
                self.assertEqual(self.mutated(setting('retention.ms', retention)), [])


class AcceptedTests(unittest.TestCase):
    def test_every_valid_example_is_accepted_with_its_contract_key(self):
        for topic in TOPICS:
            with self.subTest(topic):
                event = fixture(f'valid/{topic}.json')
                result = check(topic, event)
                self.assertIsInstance(result, events.Accepted)
                self.assertEqual(result.event, event)
                self.assertEqual(result.key, event['payload'][events.topic_entry(topic)['key']])

    def test_compatible_minor_version_is_accepted(self):
        example = fixture('consumer/compatible.json')[0]
        self.assertIsInstance(check(example['topic'], example['event']), events.Accepted)

    def test_the_exact_producer_bytes_are_accepted(self):
        for topic in TOPICS:
            with self.subTest(topic):
                key, value = events.encode(topic, fixture(f'valid/{topic}.json'))
                result = events.check_record(topic, key, value, partition=0, offset=0)
                self.assertIsInstance(result, events.Accepted)


class RejectedTests(unittest.TestCase):
    def assertRejected(self, result, code):
        self.assertIsInstance(result, events.Rejected)
        self.assertEqual(result.failure_code, code)
        events.contracts.validate_producer_event('delivery.failed', result.dlq_event)
        self.assertEqual(result.dlq_topic, events.topic_entry(result.topic)['dlq'])
        payload = result.dlq_event['payload']
        self.assertEqual((payload['source_topic'], payload['source_partition'], payload['source_offset'],
                          payload['attempt'], payload['failure_code']),
                         (result.topic, 2, 41, 1, code))
        self.assertEqual(payload['consumer'], events.topic_entry(result.topic)['consumer_group'])
        return payload

    def test_missing_correlation_is_rejected_with_a_new_correlation(self):
        for topic in TOPICS:
            with self.subTest(topic):
                event = fixture(f'invalid/{topic}.missing-correlation.json')
                result = check(topic, event)
                payload = self.assertRejected(result, 'schema_invalid')
                self.assertEqual(result.dlq_event['correlation_id'], 'generated-id')
                self.assertEqual(payload['source_event_id'], event['event_id'])

    def test_unsupported_major_version_is_rejected_and_keeps_its_correlation(self):
        for topic in TOPICS:
            with self.subTest(topic):
                event = fixture(f'invalid/{topic}.unsupported-version.json')
                result = check(topic, event)
                self.assertRejected(result, 'unsupported_version')
                self.assertEqual(result.dlq_event['correlation_id'], event['correlation_id'])

    def test_a_newer_major_is_unsupported_even_when_its_fields_changed(self):
        event = fixture('valid/photo.stored.json')
        event['schema_version'] = '2.0.0'
        del event['payload']['object_ref']
        self.assertRejected(check('photo.stored', event), 'unsupported_version')

    def test_version_that_is_not_x_y_z_is_schema_invalid(self):
        for version in ('1.0', '1.0.0-rc1', 'v1.0.0', '01.0.0', 1, None):
            with self.subTest(version=version):
                event = fixture('valid/photo.stored.json')
                event['schema_version'] = version
                self.assertRejected(check('photo.stored', event), 'schema_invalid')

    def test_malformed_values_are_rejected_without_their_ids(self):
        cases = {
            'fixture': fixture_bytes('invalid/malformed.json.txt'),
            'not utf-8': b'\xff\xfe{}',
            'array': b'[]',
            'string': b'"photo"',
            'NaN': b'{"event_id": NaN}',
            'duplicate key': b'{"event_id":"synthetic-a","event_id":"synthetic-b"}',
            'too large': b'{"x":"' + b'a' * events.MAX_EVENT_BYTES + b'"}',
            'empty': b'',
            'tombstone': None,
        }
        for name, value in cases.items():
            with self.subTest(name):
                result = events.check_record('photo.stored', b'synthetic-photo', value,
                                             partition=2, offset=41, **FIXED)
                payload = self.assertRejected(result, 'malformed')
                self.assertIsNone(payload['source_event_id'])
                self.assertEqual(result.dlq_event['correlation_id'], 'generated-id')

    def nested(self, lists):
        # The object itself is one level; each list adds one.
        return b'{"event_id":"synthetic-a","payload":' + b'[' * lists + b']' * lists + b'}'

    def test_json_nested_deeper_than_the_parser_is_malformed(self):
        # Deeper than Python 3.12's parser can recurse; Python 3.14 parses it. Malformed on both.
        value = self.nested(10_000)
        self.assertLess(len(value), events.MAX_EVENT_BYTES)
        result = events.check_record('photo.stored', b'synthetic-photo', value,
                                     partition=2, offset=41, **FIXED)
        payload = self.assertRejected(result, 'malformed')
        self.assertIsNone(payload['source_event_id'])
        self.assertEqual(result.dlq_event['correlation_id'], 'generated-id')

    def test_nesting_limit_is_the_same_on_every_python(self):
        over = events.check_record('photo.stored', b'synthetic-photo', self.nested(events.MAX_NESTING),
                                   partition=2, offset=41, **FIXED)
        self.assertRejected(over, 'malformed')
        at = events.check_record('photo.stored', b'synthetic-photo', self.nested(events.MAX_NESTING - 1),
                                 partition=2, offset=41, **FIXED)
        self.assertRejected(at, 'schema_invalid')

    def test_a_huge_major_version_is_unsupported_without_converting_it(self):
        event = fixture('valid/photo.stored.json')
        event['schema_version'] = '9' * 5000 + '.0.0'
        self.assertLess(len(events.compact(event)), events.MAX_EVENT_BYTES)
        result = check('photo.stored', event)
        payload = self.assertRejected(result, 'unsupported_version')
        self.assertEqual(payload['source_event_id'], event['event_id'])
        self.assertEqual(result.dlq_event['correlation_id'], event['correlation_id'])
        bad = fixture('valid/photo.stored.json')
        bad['schema_version'] = '9' * 5000 + '.0.0'
        bad['correlation_id'] = 'bad correlation'
        result = check('photo.stored', bad)
        self.assertRejected(result, 'unsupported_version')
        self.assertEqual(result.dlq_event['correlation_id'], 'generated-id')

    def test_record_key_must_be_the_contract_field(self):
        event = fixture('valid/photo.stored.json')
        for key in (b'synthetic-session', b'', None, b'\xff', 'synthetic-photo'):
            with self.subTest(key=key):
                result = events.check_record('photo.stored', key, events.compact(event),
                                             partition=2, offset=41, **FIXED)
                self.assertRejected(result, 'schema_invalid')

    def test_event_on_the_wrong_topic_is_rejected_by_the_subscribed_schema(self):
        event = fixture('valid/photo.stored.json')
        result = check('attendance.generated', event, key=b'synthetic-session')
        self.assertRejected(result, 'schema_invalid')
        self.assertEqual(result.dlq_topic, 'attendance.generated.notifications-dispatch.dlq')

    def test_unsafe_extension_is_rejected(self):
        event = fixture('consumer/compatible.json')[0]['event']
        event['payload']['face_embedding'] = True
        self.assertRejected(check('photo.stored', event), 'schema_invalid')

    def test_invalid_ids_are_not_copied_into_the_dlq(self):
        event = fixture('valid/recognition.completed.json')
        event['event_id'] = 'bad id with spaces'
        event['correlation_id'] = 'x' * 65
        result = check('recognition.completed', event)
        payload = self.assertRejected(result, 'schema_invalid')
        self.assertIsNone(payload['source_event_id'])
        self.assertEqual(result.dlq_event['correlation_id'], 'generated-id')

    def test_dlq_event_never_carries_the_rejected_body(self):
        event = fixture('valid/photo.stored.json')
        event['payload']['secret_note'] = 'synthetic-leak-marker'
        result = check('photo.stored', event)
        self.assertRejected(result, 'schema_invalid')
        dumped = json.dumps(result.dlq_event) + result.reason
        for value in ('synthetic-leak-marker', 'synthetic-private', 'object_ref', 'synthetic-session'):
            self.assertNotIn(value, dumped)

    def test_unknown_or_dlq_topic_is_a_caller_error(self):
        for topic in ('delivery.failed', 'photo.stored.recognition.dlq', 'photo.deleted'):
            with self.subTest(topic), self.assertRaises(ValueError):
                events.check_record(topic, b'k', b'{}', partition=0, offset=0)


class ProducerTests(unittest.TestCase):
    def test_encode_is_stable_and_compact(self):
        event = fixture('valid/attendance.generated.json')
        first = events.encode('attendance.generated', event)
        self.assertEqual(first, events.encode('attendance.generated', deepcopy(event)))
        self.assertEqual(first[0], b'synthetic-session')
        self.assertEqual(json.loads(first[1]), event)
        self.assertNotIn(b' ', first[1])

    def test_producer_refuses_what_a_consumer_would_reject_or_only_tolerate(self):
        refused = [('photo.stored', fixture('consumer/compatible.json')[0]['event'])]
        for topic in TOPICS:
            refused += [(topic, fixture(f'invalid/{topic}.missing-correlation.json')),
                        (topic, fixture(f'invalid/{topic}.unsupported-version.json'))]
        for topic, event in refused:
            with self.subTest(topic=topic, version=event['schema_version']), self.assertRaises(Exception):
                events.encode(topic, event)


class BrokerCheckTests(unittest.TestCase):
    def test_cases_cover_every_topic_with_valid_and_invalid_events(self):
        cases = {case[0]: case for case in broker_check.cases()}
        for topic in TOPICS:
            for name, expected in (('valid', 'accepted'), ('missing-correlation', 'schema_invalid'),
                                   ('unsupported-version', 'unsupported_version'),
                                   ('wrong-key', 'schema_invalid')):
                with self.subTest(topic=topic, case=name):
                    self.assertEqual(cases[f'{topic}/{name}'][1], topic)
                    self.assertEqual(cases[f'{topic}/{name}'][4], expected)
        self.assertEqual(cases['photo.stored/malformed'][4], 'malformed')

    def test_every_case_gives_its_expected_result_offline(self):
        for case_id, topic, key, value, expected in broker_check.cases():
            with self.subTest(case_id):
                result = events.check_record(topic, key, value, partition=0, offset=0)
                got = 'accepted' if isinstance(result, events.Accepted) else result.failure_code
                self.assertEqual(got, expected)

    def dlq_case(self):
        event = fixture('invalid/photo.stored.missing-correlation.json')
        rejected = check('photo.stored', event)
        published = (rejected.dlq_topic, None, events.compact(rejected.dlq_event))
        rejection = ('photo.stored/missing-correlation', ('photo.stored', 2, 41), rejected)
        return rejection, published, (rejected.dlq_topic, 0, 7)

    def check_dlq(self, key, value):
        rejection, published, position = self.dlq_case()
        message = mock.Mock(**{'key.return_value': key, 'value.return_value': value})
        failures = []
        counts = broker_check.check_dlq_records([rejection], [published], [position], {position: message}, failures)
        return failures, counts

    def test_dlq_record_read_back_as_published_passes(self):
        _, (topic, key, value), _ = self.dlq_case()
        self.assertEqual(self.check_dlq(key, value), ([], {topic: 1}))

    def test_dlq_record_read_back_with_other_content_fails(self):
        # A different but valid failure code, same source coordinates: still not what was sent.
        _, (_, key, value), _ = self.dlq_case()
        substituted = json.loads(value)
        substituted['payload']['failure_code'] = 'dependency_unavailable'
        events.contracts.validate_producer_event('delivery.failed', substituted)
        for name, (got_key, got_value) in {
            'failure code': (key, events.compact(substituted)),
            'key': (b'synthetic-photo', value),
            'whitespace': (key, value + b' '),
        }.items():
            with self.subTest(name):
                failures, counts = self.check_dlq(got_key, got_value)
                self.assertEqual(counts, {})
                self.assertIn('differs from the one published', failures[0])

    def test_existing_broker_needs_explicit_consent(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit) as raised:
            broker_check.main(['--bootstrap', 'localhost:9092'])
        self.assertEqual(raised.exception.code, 2)

    def test_new_topics_are_waited_for_until_listed_with_leaders(self):
        # The CI race: create_topics had returned, but the metadata did not list the topic yet.
        def topic(leader):
            return mock.Mock(error=None, partitions={0: mock.Mock(leader=leader)})
        views = [{}, {'photo.stored': topic(-1)}, {'photo.stored': topic(1)}]
        admin = mock.Mock()
        admin.list_topics.side_effect = [mock.Mock(topics=v) for v in views]
        sleeps = []
        topics = broker_check.wait_for_topics(admin, ['photo.stored'], sleep=sleeps.append)
        self.assertEqual(topics['photo.stored'].partitions[0].leader, 1)
        self.assertEqual(len(sleeps), 2)

    def test_topics_that_never_appear_fail_with_their_names(self):
        admin = mock.Mock()
        admin.list_topics.return_value = mock.Mock(topics={})
        with self.assertRaises(SystemExit) as raised:
            broker_check.wait_for_topics(admin, ['photo.stored'], timeout=0, sleep=lambda s: None)
        self.assertIn('photo.stored', str(raised.exception))

    def test_throwaway_broker_uses_the_pinned_image_on_loopback_only(self):
        with mock.patch.object(broker_check.subprocess, 'run') as run:
            name, bootstrap = broker_check.start_broker()
        command = run.call_args.args[0]
        port = bootstrap.rsplit(':', 1)[1]
        self.assertEqual(command[-1], broker_check.kafka_image())
        self.assertIn('@sha256:', command[-1])
        self.assertIn(f'127.0.0.1:{port}:9092', command)
        self.assertIn('KAFKA_AUTO_CREATE_TOPICS_ENABLE=false', command)
        self.assertIn(f'KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://127.0.0.1:{port}', command)
        self.assertTrue(name.startswith('cirrus-kafka-check-'))
        self.assertIn('--rm', command)


if __name__ == '__main__':
    unittest.main()
