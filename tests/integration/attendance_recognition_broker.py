"""Opt-in #188 regression: real Kafka records through Attendance into private PostgreSQL.

Run with CIRRUS_POSTGRES_TESTS=1 python -m tests.integration.attendance_recognition_broker.
The broker and database are disposable; no external broker or database is accepted.
"""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
import time
import unittest
import uuid

import confluent_kafka as kafka
import confluent_kafka.admin  # noqa: F401

from scripts.kafka import broker_check, events, retry
from services.attendance import recognition_consumer as consumer
from services.attendance.clients import Dependencies, RestClient
from services.attendance.finalization_outbox import KafkaPublisher
from tests import test_postgresql_access_rights as fixture
from tests import test_postgresql_attendance_recognition_consumer as existing
from tests.integration.storage_kafka_ai import ConfluentBroker
from tests.keystone_fixtures import ATTENDANCE_SERVICE
from tests.test_postgresql_attendance_role import as_role, role_sql


class RealBrokerAttendanceTests(fixture.AccessRightsFixture):
    make_case = existing.AttendanceRecognitionConsumerPostgresTests.make_case
    revision = existing.AttendanceRecognitionConsumerPostgresTests.revision

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cluster.sql(role_sql(cls.cluster.env['PGDATABASE']))
        name = broker_check.broker_name()
        cls.addClassCleanup(broker_check.stop_broker, name)
        _, cls.bootstrap = broker_check.start_broker(name)
        admin = broker_check.wait_for_broker(kafka, cls.bootstrap)
        broker_check.apply_topics(kafka, admin)

    def setUp(self):
        super().setUp()
        self.group = 'cirrus-188-' + uuid.uuid4().hex
        self.publisher = KafkaPublisher({'bootstrap.servers': self.bootstrap})
        self.reader = None
        self.addCleanup(self.close_reader)

    def close_reader(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def send(self, doc):
        key, value = events.encode(consumer.TOPIC, doc)
        self.assertTrue(self.publisher.publish(consumer.TOPIC, key, value))

    def poll(self):
        if self.reader is None:
            self.reader = kafka.Consumer({'bootstrap.servers': self.bootstrap, 'group.id': self.group,
                                          'auto.offset.reset': 'earliest', 'enable.auto.commit': False,
                                          'enable.auto.offset.store': False})
            self.reader.subscribe([consumer.TOPIC])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            record = self.reader.poll(1)
            if record is not None:
                if record.error():
                    self.fail(str(record.error()))
                return record
        self.fail('Kafka record did not arrive')

    def process(self, record, publish=None, commit=None, fetch=None):
        return consumer.process_message(
            record, as_role(self.connect), fetch or self.links.result,
            publish or self.publisher.publish,
            commit or (lambda msg: consumer.checked_commit(self.reader, msg)), policy=retry.NO_RETRY)

    def test_real_broker_commit_crash_conflict_and_failed_dlq(self):
        bearer, session, doc = self.make_case('broker-crash')
        before = self.revision(session)
        self.send(doc)
        record = self.poll()
        bad_bearer = self.keystone.service_token(ATTENDANCE_SERVICE, project='synthetic-wrong-project')
        bad_client = RestClient(f"http://127.0.0.1:{self.ports['recognition']}/api/v1/recognition",
                                lambda: bad_bearer, synthetic_http=True)
        with self.assertRaises(consumer.RetryExhausted):
            self.process(record, fetch=Dependencies(None, bad_client).result)
        self.assertEqual(self.revision(session), before)
        position = (record.partition(), record.offset())
        self.close_reader()
        record = self.poll()
        self.assertEqual((record.partition(), record.offset()), position)

        def crash(_record):
            raise RuntimeError('synthetic crash after database commit')

        with self.assertRaisesRegex(RuntimeError, 'synthetic crash'):
            self.process(record, commit=crash)
        self.assertEqual(self.revision(session), before + 1)
        position = (record.partition(), record.offset())
        self.close_reader()
        replay = self.poll()
        self.assertEqual((replay.partition(), replay.offset()), position)
        self.assertEqual(self.process(replay), 'duplicate')
        self.send(doc)
        self.assertEqual(self.process(self.poll()), 'duplicate')
        conflict = deepcopy(doc)
        conflict['payload']['outcome'] = 'failed'
        self.send(conflict)
        bad = self.poll()
        position = (bad.partition(), bad.offset())
        with self.assertRaisesRegex(RuntimeError, 'DLQ not confirmed'):
            self.process(bad, publish=lambda *_: False)
        self.close_reader()
        replay = self.poll()
        self.assertEqual((replay.partition(), replay.offset()), position)
        self.assertEqual(self.process(replay), 'dlq')
        self.assertEqual(self.revision(session), before + 1)
        path = '/sessions/' + session['session_id']
        body = dict(self.review, snapshot_id=session['snapshot_id'], roster_version=session['roster_version'],
                    recognition_result_id=doc['payload']['result_id'], expected_revision=before + 1)
        reviewed = deepcopy(doc)
        reviewed['event_id'] += '-reviewed'
        self.send(reviewed)
        in_fetch, resume = Event(), Event()

        def blocked_fetch(*args):
            result = self.links.result(*args)
            in_fetch.set()
            if not resume.wait(20):
                raise RuntimeError('review coordination timed out')
            return result

        record = self.poll()
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(self.process, record, fetch=blocked_fetch)
            try:
                self.assertTrue(in_fetch.wait(20))
                status, review = self.request('POST', 'attendance', path + '/reviews', bearer, body,
                                              key='broker-review')
                self.assertEqual(status, 201)
            finally:
                resume.set()
            self.assertEqual(pending.result(timeout=30), 'protected')
        self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', bearer,
                                      self.final_body(review), key='broker-final')[0], 201)
        status, csv = self.request('GET', 'attendance', path + '/export', bearer)
        self.assertEqual(status, 200)
        golden = Path('tests/fixtures/attendance/expected-reviewed.csv').read_text()
        self.assertEqual(csv, golden)
        finalized = deepcopy(doc)
        finalized['event_id'] += '-finalized'
        self.send(finalized)
        self.assertEqual(self.process(self.poll()), 'protected')
        self.assertEqual(self.request('GET', 'attendance', path + '/export', bearer), (200, golden))

        other_bearer, other_session, stale = self.make_case('broker-stale')
        self.assertEqual(self.upload(other_bearer, other_session['session_id'], 'broker-replacement')[0], 201)
        old_revision = self.revision(other_session)
        self.send(stale)
        self.assertEqual(self.process(self.poll()), 'dlq')
        self.assertEqual(self.revision(other_session), old_revision)
        mismatch = deepcopy(doc)
        mismatch['event_id'] += '-mismatch'
        mismatch['payload']['job_id'] = 'synthetic-wrong-job'
        self.send(mismatch)
        self.assertEqual(self.process(self.poll()), 'dlq')
        wrong_session = deepcopy(doc)
        wrong_session['event_id'] += '-wrong-session'
        wrong_session['payload']['session_id'] = other_session['session_id']
        self.send(wrong_session)
        self.assertEqual(self.process(self.poll()), 'dlq')
        self.assertEqual(self.revision(other_session), old_revision)

        marker = b'synthetic-private-image-bytes-and-embedding-marker'
        self.assertTrue(self.publisher.publish(consumer.TOPIC, b'synthetic-session', marker))
        self.assertEqual(self.process(self.poll()), 'dlq')
        letters = ConfluentBroker(kafka, self.bootstrap).records(consumer.DLQ)
        self.assertGreaterEqual(len(letters), 5)
        for _key, value in letters:
            self.assertNotIn(marker, value)


if __name__ == '__main__':
    unittest.main()
