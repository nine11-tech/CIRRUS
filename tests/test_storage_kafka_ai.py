"""S02-14 Storage -> Kafka -> AI integration contract test, offline (fake broker).

The same scenario runs against a real throwaway broker with `make storage-kafka-ai-check`.
"""
from copy import deepcopy
from hashlib import md5
import importlib.util
import json
import base64
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('storage_kafka_ai', ROOT / 'tests/integration/storage_kafka_ai.py')
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)
events, swift = pipeline.events, pipeline.swift

PHOTO, RESULT = pipeline.PHOTO, pipeline.RESULT
DLQ = events.topic_entry(PHOTO)['dlq']
FIXED = {'now': lambda: '2026-01-01T10:02:00Z'}
CONTENT = pipeline.CONTENT
BINDING = pipeline.BINDING


def counter(prefix='synthetic-id'):
    state = {'n': 0}

    def make_id():
        state['n'] += 1
        return f'{prefix}-{state["n"]}'
    return make_id


class Clock:
    def __init__(self, now=1_800_000_000):
        self.now = now

    def __call__(self):
        return self.now


class Pipeline:
    """One storage, outbox, broker and recognition stub wired together, as in replay()."""

    def __init__(self, *, faults=None, refuse=(), recognize=None, clock=None, fetch_failures=None):
        self.clock = clock or Clock()
        self.storage = pipeline.StorageStub(faults=faults, clock=self.clock, fetch_failures=fetch_failures)
        self.outbox = pipeline.Outbox()
        self.broker = pipeline.FakeBroker(refuse=refuse)
        self.uploader = pipeline.UploadCoordinator(self.storage, self.outbox, make_id=counter('upload'), **FIXED)
        self.seen = []
        self.waits = []

        def default(content):
            self.seen.append(content)
            return 'completed'
        self.recognition = pipeline.RecognitionStub(self.storage, recognize=recognize or default,
                                                    make_id=counter('recognition'), **FIXED)

    def upload(self, photo_id='synthetic-photo-ok', content=CONTENT, binding=BINDING,
               correlation_id='synthetic-correlation'):
        return self.uploader.upload(binding, photo_id, content, correlation_id=correlation_id)

    def publish(self):
        return self.outbox.publish(self.broker)

    def recognize(self):
        return pipeline.run_recognition(self.broker, self.recognition, sleep=self.waits.append, rand=lambda: 0.5)

    def stored(self):
        return self.broker.records(PHOTO)

    def results(self):
        return [json.loads(value) for _, value in self.broker.records(RESULT)]

    def dlq(self):
        return [json.loads(value) for _, value in self.broker.records(DLQ)]


def stats(**changes):
    return {'completed': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0, **changes}


class ReplayTests(unittest.TestCase):
    """Criterion 1: a synthetic upload replayed through a broker, stub storage and recognition."""

    def test_upload_reaches_recognition_through_the_broker(self):
        p = Pipeline()
        self.assertEqual(p.upload(), pipeline.Upload('synthetic-photo-ok', 'stored'))
        self.assertEqual(p.publish(), 1)
        [(key, value)] = p.stored()
        self.assertEqual(key, b'synthetic-photo-ok')
        event = json.loads(value)
        events.contracts.validate_producer_event(PHOTO, event)  # The strict producer schema.
        self.assertEqual(event['payload']['object_ref'], {
            'container': pipeline.CONTAINER, 'object_id': 'synthetic-photo-ok',
            'etag': md5(CONTENT, usedforsecurity=False).hexdigest()})
        self.assertNotIn(CONTENT, value)  # A reference only, never the photo bytes.

        self.assertEqual(p.recognize(), stats(completed=1))
        self.assertEqual(p.seen, [CONTENT])  # The recognizer got the bytes that were uploaded.
        self.assertIn(('synthetic-photo-ok', pipeline.RECOGNIZER), p.storage.reads)
        [(result_key, _)] = p.broker.records(RESULT)
        [result] = p.results()
        events.contracts.validate_producer_event(RESULT, result)
        self.assertEqual(result_key, b'synthetic-session')
        self.assertEqual(result['correlation_id'], 'synthetic-correlation')
        for field in ('session_id', 'snapshot_id', 'roster_version'):
            self.assertEqual(result['payload'][field], event['payload'][field])
        self.assertEqual(result['payload']['outcome'], 'completed')
        self.assertEqual(p.dlq(), [])

    def test_recognition_outcome_comes_from_the_stub(self):
        for outcome in ('completed', 'incomplete', 'failed'):
            with self.subTest(outcome=outcome):
                p = Pipeline(recognize=lambda content, o=outcome: o)
                p.upload()
                p.publish()
                p.recognize()
                self.assertEqual([r['payload']['outcome'] for r in p.results()], [outcome])

    def test_committed_offsets_mean_a_restart_reads_nothing(self):
        p = Pipeline()
        p.upload()
        p.publish()
        p.recognize()
        self.assertEqual(p.recognize(), stats())
        self.assertEqual(len(p.results()), 1)

    def test_the_photo_is_private_to_uploader_and_recognition(self):
        p = Pipeline()
        p.upload()
        ref = p.storage.resolve(json.loads(p.outbox.rows[0]['value'])['payload']['object_ref'])
        self.assertEqual(p.storage.fetch(ref, actor=pipeline.RECOGNIZER), CONTENT)
        with self.assertRaises(swift.AccessDenied):
            p.storage.fetch(ref, actor='synthetic-other-worker')

    def test_replay_scenario_passes_on_the_fake_broker(self):
        lines = []
        problems = pipeline.replay(pipeline.FakeBroker(), log=lines.append, **FIXED, make_id=counter())
        self.assertEqual(problems, [])
        self.assertIn('records photo.stored=1 recognition.completed=1 dlq=0', lines)
        self.assertEqual(sum('state=failed' in line for line in lines), len(pipeline.uploads()) - 1)

    def test_scenario_covers_every_storage_fault(self):
        faults = set(pipeline.storage_faults().values())
        self.assertEqual(faults, set(pipeline.StorageStub.FAULTS))
        photos = {photo for _, _, photo, _, _ in pipeline.uploads()}
        self.assertLessEqual(set(pipeline.storage_faults()), photos)


class UploadFailureTests(unittest.TestCase):
    """Criterion 2: an upload failure never produces photo.stored."""

    def assert_no_photo_stored(self, p, result, failure):
        self.assertEqual(result.state, 'failed')
        self.assertEqual(result.failure, failure)
        self.assertEqual(p.outbox.rows, [])
        self.assertEqual(p.publish(), 0)
        self.assertEqual(p.stored(), [])
        self.assertEqual(p.recognize(), stats())
        self.assertEqual((p.results(), p.dlq(), p.seen), ([], [], []))

    def test_storage_errors(self):
        for fault in ('unavailable', 'timeout', 'denied'):
            with self.subTest(fault=fault):
                p = Pipeline(faults={'synthetic-photo-ok': fault})
                self.assert_no_photo_stored(p, p.upload(), 'storage_failed')

    def test_writes_that_cannot_be_confirmed(self):
        for fault in ('truncated', 'wrong_etag', 'corrupted', 'wrong_object', 'no_reference', 'lost_after_write',
                      'readback_timeout', 'readback_unavailable'):
            with self.subTest(fault=fault):
                p = Pipeline(faults={'synthetic-photo-ok': fault})
                self.assert_no_photo_stored(p, p.upload(), 'storage_unconfirmed')

    def test_read_back_errors_do_not_escape_the_upload(self):
        # A network client's timeout or lost connection on the read-back is not a
        # SwiftAdapterError; it must still end as an unconfirmed upload, not an exception.
        for fault, error in pipeline.StorageStub.READBACK_ERRORS.items():
            with self.subTest(fault=fault):
                p = Pipeline(faults={'synthetic-photo-ok': fault})
                with self.assertRaises(error):
                    p.storage.fetch(p.storage.adapter.upload(
                        container=pipeline.CONTAINER, object_id='synthetic-photo-ok', content=CONTENT,
                        actor=pipeline.UPLOADER, retention_seconds=60), actor=pipeline.UPLOADER)
                p = Pipeline(faults={'synthetic-photo-ok': fault})
                self.assert_no_photo_stored(p, p.upload(), 'storage_unconfirmed')
                self.assertEqual(p.storage.reads, [('synthetic-photo-ok', pipeline.UPLOADER)])

    def test_storage_rejects_the_object(self):
        p = Pipeline()
        self.assert_no_photo_stored(p, p.upload(content=b''), 'storage_failed')

    def test_invalid_binding_is_refused_before_storage(self):
        for field, value in (('session_id', 'not a valid id'), ('roster_version', 0),
                             ('module_id', None), ('snapshot_id', 'x' * 65)):
            with self.subTest(field=field):
                p = Pipeline()
                result = p.upload(binding={**BINDING, field: value})
                self.assertEqual(p.storage.writes, [])
                self.assert_no_photo_stored(p, result, 'invalid_binding')
        p = Pipeline()
        self.assert_no_photo_stored(p, p.upload(photo_id='bad photo id'), 'invalid_binding')
        self.assertEqual(p.storage.writes, [])
        p = Pipeline()
        self.assert_no_photo_stored(p, p.upload(correlation_id=''), 'invalid_binding')
        binding = dict(BINDING)
        del binding['module_id']
        p = Pipeline()
        self.assert_no_photo_stored(p, p.upload(binding=binding), 'invalid_binding')

    def test_second_upload_of_the_same_photo_adds_no_event(self):
        p = Pipeline()
        p.upload()
        self.assertEqual(p.upload(content=CONTENT + b'!'), pipeline.Upload('synthetic-photo-ok', 'failed', 'storage_failed'))
        p.publish()
        self.assertEqual(len(p.stored()), 1)

    def test_only_the_confirmed_upload_of_a_batch_is_announced(self):
        faults = {f'synthetic-photo-{n}': fault for n, fault in enumerate(pipeline.StorageStub.FAULTS)}
        p = Pipeline(faults=faults)
        for photo in faults:
            self.assertEqual(p.upload(photo_id=photo).state, 'failed')
        p.upload(photo_id='synthetic-photo-ok')
        p.upload(photo_id='synthetic-photo-empty', content=b'')
        p.publish()
        self.assertEqual([key for key, _ in p.stored()], [b'synthetic-photo-ok'])
        self.assertEqual(p.recognize(), stats(completed=1))
        self.assertEqual(len(p.results()), 1)

    def test_unconfirmed_object_is_never_read_by_recognition(self):
        p = Pipeline(faults={'synthetic-photo-ok': 'truncated'})
        p.upload()
        p.publish()
        p.recognize()
        self.assertNotIn(pipeline.RECOGNIZER, [actor for _, actor in p.storage.reads])


class OutboxTests(unittest.TestCase):
    def test_unconfirmed_publish_stays_in_the_outbox_and_goes_once_later(self):
        p = Pipeline(refuse={PHOTO})
        p.upload()
        self.assertEqual(p.publish(), 0)
        self.assertEqual(p.stored(), [])
        self.assertEqual(len(p.outbox.unpublished()), 1)
        row = dict(p.outbox.rows[0])
        p.broker.refuse.clear()
        self.assertEqual(p.publish(), 1)
        self.assertEqual(p.publish(), 0)
        self.assertEqual(p.stored(), [(row['key'], row['value'])])  # Same key and bytes on retry.

    def test_unknown_topic_is_not_confirmed(self):
        broker = pipeline.FakeBroker()
        self.assertEqual(broker.send([('photo.uploaded', b'k', b'v'), (PHOTO, b'k', b'v')]), [1])


class RecognitionTests(unittest.TestCase):
    def stored_record(self):
        p = Pipeline()
        p.upload()
        return p, p.outbox.rows[0]['key'], p.outbox.rows[0]['value']

    def test_duplicate_delivery_creates_one_result(self):
        p, key, value = self.stored_record()
        p.broker.send([(PHOTO, key, value), (PHOTO, key, value)])
        self.assertEqual(p.recognize(), stats(completed=1, duplicate=1))
        self.assertEqual(len(p.results()), 1)
        self.assertEqual(p.seen, [CONTENT])

    def test_same_photo_with_other_content_is_not_reprocessed(self):
        p, key, value = self.stored_record()
        other = json.loads(value)
        other['payload']['roster_version'] = 2
        p.broker.send([(PHOTO, key, value), (PHOTO, *events.encode(PHOTO, other))])
        self.assertEqual(p.recognize(), stats(completed=1, conflict=1))
        self.assertEqual(len(p.results()), 1)
        self.assertEqual(len(p.dlq()), 1)
        self.assertEqual(p.dlq()[0]['payload']['failure_code'], 'schema_invalid')

    def test_invalid_records_go_to_the_dlq_without_recognition(self):
        p, key, value = self.stored_record()
        event = json.loads(value)
        no_correlation = deepcopy(event)
        del no_correlation['correlation_id']
        cases = [(b'synthetic-other', value, 'schema_invalid'),
                 (key, b'{not json', 'malformed'),
                 (key, events.compact(no_correlation), 'schema_invalid'),
                 (key, events.compact({**event, 'schema_version': '2.0.0'}), 'unsupported_version')]
        p.broker.send([(PHOTO, k, v) for k, v, _ in cases])
        self.assertEqual(p.recognize(), stats(rejected=4))
        self.assertEqual([d['payload']['failure_code'] for d in p.dlq()], [code for *_, code in cases])
        self.assertEqual((p.results(), p.seen), ([], []))
        for failed in p.dlq():
            events.contracts.validate_producer_event('delivery.failed', failed)
            serialized = json.dumps(failed)
            self.assertNotIn(base64.b64encode(CONTENT).decode(), serialized)
            self.assertNotIn(CONTENT.hex(), serialized)

    def test_reference_without_a_matching_object_goes_to_the_dlq(self):
        for change in ('etag', 'object_id', 'expired'):
            with self.subTest(change=change):
                p, key, value = self.stored_record()
                event = json.loads(value)
                if change == 'etag':
                    event['payload']['object_ref']['etag'] = 'f' * 32
                elif change == 'object_id':
                    event['payload']['object_ref']['object_id'] = 'synthetic-photo-missing'
                else:
                    p.clock.now += pipeline.RETENTION_SECONDS
                p.broker.send([(PHOTO, key, events.compact(event))])
                self.assertEqual(p.recognize(), stats(rejected=1))
                [failed] = p.dlq()
                # S03-05: a reference no object matches yet is retried with backoff first (Swift is
                # eventually consistent); an expired object never comes back, so it is not retried.
                # The DLQ record carries the real attempt count.
                self.assertEqual(failed['payload']['failure_code'], 'dependency_unavailable')
                expected = (1, []) if change == 'expired' else (4, [1.0, 5.0, 25.0])
                self.assertEqual((failed['payload']['attempt'], p.waits), expected)
                self.assertEqual(failed['correlation_id'], 'synthetic-correlation')
                self.assertEqual((p.results(), p.seen), ([], []))

    def test_a_storage_outage_is_retried_and_the_photo_recognized_once(self):
        p = Pipeline(fetch_failures={'synthetic-photo-ok': 2})
        p.upload()
        p.publish()
        self.assertEqual(p.recognize(), stats(completed=1))
        self.assertEqual(p.waits, [1.0, 5.0])
        self.assertEqual((len(p.results()), p.dlq(), p.seen), (1, [], [CONTENT]))

    def test_a_storage_outage_that_outlasts_the_retries_goes_to_the_dlq_once(self):
        p = Pipeline(fetch_failures={'synthetic-photo-ok': None})
        p.upload()
        p.publish()
        self.assertEqual(p.recognize(), stats(rejected=1))
        [failed] = p.dlq()
        self.assertEqual((failed['payload']['failure_code'], failed['payload']['attempt']), ('dependency_unavailable', 4))
        self.assertEqual(failed['correlation_id'], 'synthetic-correlation')
        self.assertEqual(p.recognition.jobs, {})  # Not remembered: a replay after the fix recognizes it.
        self.assertEqual(p.recognize(), stats())   # Committed: a restart does not read it again.

    def test_unconfirmed_result_leaves_the_offset_uncommitted(self):
        p, key, value = self.stored_record()
        p.broker.send([(PHOTO, key, value)])
        p.broker.refuse.add(RESULT)
        with self.assertRaises(pipeline.DeliveryFailed):
            p.recognize()
        self.assertEqual(p.broker.committed, {})
        self.assertEqual(p.recognition.jobs, {})
        p.broker.refuse.clear()
        self.assertEqual(p.recognize(), stats(completed=1))  # Read again, handled once.
        self.assertEqual(len(p.results()), 1)

    def test_unconfirmed_dlq_record_leaves_the_offset_uncommitted(self):
        p = Pipeline(refuse={DLQ})
        p.broker.send([(PHOTO, b'synthetic-photo', b'{not json')])
        with self.assertRaises(pipeline.DeliveryFailed):
            p.recognize()
        self.assertEqual(p.broker.committed, {})


class ConfluentBrokerTests(unittest.TestCase):
    """The real-broker adapter's commit check, without a broker."""

    class Partition:
        def __init__(self, topic, partition, offset, error=None):
            self.topic, self.partition, self.offset, self.error = topic, partition, offset, error

    def commit_with(self, result):
        broker = pipeline.ConfluentBroker(kafka=None, bootstrap='unused')
        broker._consumer = type('C', (), {'commit': lambda self, **kw: result})()
        broker.commit(pipeline.FakeMessage(PHOTO, 2, 7, b'k', b'v'))

    def test_exact_confirmation_is_accepted(self):
        self.commit_with([self.Partition(PHOTO, 2, 8)])

    def test_anything_else_stops(self):
        for result in ([], None, [self.Partition(PHOTO, 2, 7)], [self.Partition(PHOTO, 1, 8)],
                       [self.Partition(PHOTO, 2, 8, error='synthetic')]):
            with self.subTest(result=result), self.assertRaises(pipeline.CommitFailed):
                self.commit_with(result)

    def test_commit_error_stops(self):
        def refused(self, **kw):
            raise RuntimeError('synthetic commit failure')
        broker = pipeline.ConfluentBroker(kafka=None, bootstrap='unused')
        broker._consumer = type('C', (), {'commit': refused})()
        with self.assertRaises(pipeline.CommitFailed):
            broker.commit(pipeline.FakeMessage(PHOTO, 2, 7, b'k', b'v'))

    def fake_kafka(self, *, assign):
        closed = []

        class Consumer:
            def __init__(self, config):
                pass

            def subscribe(self, topics, on_assign):
                if assign:
                    on_assign(self, [])

            def poll(self, timeout):
                return None

            def close(self):
                closed.append(True)
        return type('Kafka', (), {'Consumer': Consumer}), closed

    def test_consume_without_assignment_stops_within_the_bound(self):
        kafka, closed = self.fake_kafka(assign=False)
        broker = pipeline.ConfluentBroker(kafka, 'unused', idle_seconds=0.01, assign_seconds=0.05)
        with self.assertRaisesRegex(RuntimeError, 'no partitions assigned within 0.05 s'):
            list(broker.consume(PHOTO, 'synthetic-group'))
        self.assertEqual(closed, [True])

    def test_consume_after_assignment_ends_when_idle(self):
        kafka, closed = self.fake_kafka(assign=True)
        broker = pipeline.ConfluentBroker(kafka, 'unused', idle_seconds=0.01, assign_seconds=0.05)
        self.assertEqual(list(broker.consume(PHOTO, 'synthetic-group')), [])
        self.assertEqual(closed, [True])

    def test_watermarks_retry_only_retriable_errors(self):
        class Error:
            def __init__(self, retriable, code):
                self._retriable, self._code = retriable, code

            def retriable(self):
                return self._retriable

            def code(self):
                return self._code

        class KafkaException(Exception):
            pass

        codes = type('KafkaError', (), {'NOT_LEADER_FOR_PARTITION': 6, 'LEADER_NOT_AVAILABLE': 5,
                                        'UNKNOWN_TOPIC_OR_PART': 3})
        kafka = type('Kafka', (), {'KafkaException': KafkaException, 'KafkaError': codes,
                                   'TopicPartition': staticmethod(lambda *a: a)})
        broker = pipeline.ConfluentBroker(kafka, 'unused')
        for error, expected in (((True, 99), (0, 3)), ((False, 6), (0, 3)), ((False, 5), (0, 3)),
                                ((False, 3), (0, 3)), ((False, 99), KafkaException)):
            calls = []

            def watermarks(tp, timeout, error=error):
                calls.append(tp)
                if len(calls) == 1:
                    raise KafkaException(Error(*error))
                return 0, 3
            consumer = type('C', (), {'get_watermark_offsets': staticmethod(watermarks)})
            with self.subTest(error=error), mock.patch.object(pipeline.time, 'sleep'):
                if expected is KafkaException:
                    with self.assertRaises(KafkaException):
                        broker._watermarks(consumer, PHOTO, 0)
                    self.assertEqual(len(calls), 1)
                else:
                    self.assertEqual(broker._watermarks(consumer, PHOTO, 0), expected)
                    self.assertEqual(len(calls), 2)


class BrokerCheckTests(unittest.TestCase):
    def test_topics_with_records_are_refused(self):
        broker = pipeline.FakeBroker()
        self.assertEqual(pipeline.used_topics(broker), [])
        broker.send([(RESULT, b'synthetic-session', b'{}')])
        self.assertEqual(pipeline.used_topics(broker),
                         ['recognition.completed already holds records; use a fresh broker'])

    def test_bootstrap_requires_the_synthetic_records_flag(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit) as exit_:
            pipeline.main(['--bootstrap', '127.0.0.1:9092'])
        self.assertEqual(exit_.exception.code, 2)

    def test_check_records_reports_each_difference(self):
        broker = pipeline.FakeBroker()
        self.assertEqual(pipeline.replay(broker, log=lambda line: None, **FIXED, make_id=counter()), [])
        stored, results = broker.records(PHOTO), broker.records(RESULT)
        self.assertEqual(pipeline.check_records(stored, results, [], [CONTENT]), [])
        result = json.loads(results[0][1])

        def changed(**fields):
            event = deepcopy(result)
            for name, value in fields.items():
                (event if name == 'correlation_id' else event['payload'])[name] = value
            return [events.encode(RESULT, event)]
        photo = json.loads(stored[0][1])
        photo['payload']['object_ref']['etag'] = 'f' * 32
        cases = {
            'correlation': (stored, changed(correlation_id='synthetic-other'), [], [CONTENT]),
            'session_id': (stored, changed(session_id='synthetic-other'), [], [CONTENT]),
            'snapshot_id': (stored, changed(snapshot_id='synthetic-other'), [], [CONTENT]),
            'roster_version': (stored, changed(roster_version=2), [], [CONTENT]),
            'object_ref': ([events.encode(PHOTO, photo)], results, [], [CONTENT]),
            'recognizer': (stored, results, [], []),
            'two results': (stored, results * 2, [], [CONTENT]),
            'DLQ': (stored, results, [(None, b'{}')], [CONTENT]),
        }
        for name, args in cases.items():
            with self.subTest(name):
                self.assertEqual(len(pipeline.check_records(*args)), 1)

        # Records that agree with each other but not with the upload are still reported:
        # each is compared with the binding and correlation ID the upload was made with.
        def both(**fields):
            photo_event, result_event = json.loads(stored[0][1]), deepcopy(result)
            for name, value in fields.items():
                for event in (photo_event, result_event):
                    (event if name == 'correlation_id' else event['payload'])[name] = value
            return [events.encode(PHOTO, photo_event)], [events.encode(RESULT, result_event)]
        module_changed = json.loads(stored[0][1])
        module_changed['payload']['module_id'] = 'synthetic-other'
        for name, (photo_records, result_records), expected in (
                ('session in both', both(session_id='synthetic-other'), 2),
                ('snapshot in both', both(snapshot_id='synthetic-other'), 2),
                ('roster version in both', both(roster_version=2), 2),
                ('correlation in both', both(correlation_id='synthetic-other'), 2),
                ('module in photo.stored', ([events.encode(PHOTO, module_changed)], results), 1)):
            with self.subTest(name):
                problems = pipeline.check_records(photo_records, result_records, [], [CONTENT])
                self.assertEqual(len(problems), expected, problems)

    def test_replay_finds_a_photo_stored_from_a_failed_upload(self):
        """check_records itself: an extra photo.stored record is reported."""
        broker = pipeline.FakeBroker()
        self.assertEqual(pipeline.replay(broker, log=lambda line: None, **FIXED, make_id=counter()), [])
        extra = json.loads(broker.records(PHOTO)[0][1])
        extra['payload']['photo_id'] = extra['payload']['object_ref']['object_id'] = 'synthetic-photo-timeout'
        stored = broker.records(PHOTO) + [events.encode(PHOTO, extra)]
        problems = pipeline.check_records(stored, broker.records(RESULT), [], [CONTENT])
        self.assertEqual(len(problems), 1)
        self.assertIn('photo.stored keys', problems[0])


if __name__ == '__main__':
    unittest.main()
