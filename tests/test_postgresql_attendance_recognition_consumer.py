"""Opt-in real PostgreSQL / existing scoped synthetic Keystone integration (#188)."""
import unittest
from copy import deepcopy
from unittest.mock import Mock

from scripts.kafka import retry
from services.attendance import recognition_consumer as consumer
from tests import test_postgresql_access_rights as fixture
from tests.test_attendance_recognition_consumer import event, message
from tests.test_postgresql_attendance_role import as_role, role_sql


class AttendanceRecognitionConsumerPostgresTests(fixture.AccessRightsFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cluster.sql(role_sql(cls.cluster.env['PGDATABASE']))

    def make_case(self, name):
        bearer = self.keystone.login()
        session, _photo, rid = self.recognized(bearer, name)
        canonical = self.links.result(rid, fixture.TRACE)
        doc = event()
        doc['event_id'] = 'synthetic-event-' + name
        doc['correlation_id'] = fixture.TRACE
        doc['payload'] = {k: canonical[k] for k in consumer.BINDING}
        return bearer, session, doc

    def receive(self, doc, commit):
        msg = message(doc)
        msg.key.return_value = doc['payload']['session_id'].encode()
        publish = Mock(return_value=True)
        outcome = consumer.process_message(msg, as_role(self.connect), self.links.result, publish, commit,
                                           policy=retry.NO_RETRY)
        return outcome, publish

    def revision(self, session):
        with self.connect() as db:
            return db.execute('SELECT revision FROM attendance.sessions WHERE session_id=%s',
                              (session['session_id'],)).fetchone()['revision']

    def test_commit_crash_replay_conflict_and_human_csv(self):
        bearer, session, doc = self.make_case('consumer-replay')
        revision = self.revision(session)
        # A failed offset acknowledgment occurs AFTER the real DB transaction.
        with self.assertRaisesRegex(RuntimeError, 'synthetic commit failure'):
            self.receive(doc, Mock(side_effect=RuntimeError('synthetic commit failure')))
        self.assertEqual(self.revision(session), revision + 1)
        ack = Mock()
        self.assertEqual(self.receive(doc, ack)[0], 'duplicate')
        changed = deepcopy(doc)
        changed['payload']['outcome'] = 'failed'
        result, publish = self.receive(changed, ack)
        self.assertEqual(result, 'dlq')
        publish.assert_called_once()
        self.assertEqual(self.revision(session), revision + 1)
        new_id = deepcopy(doc)
        new_id['event_id'] += '-again'
        self.assertEqual(self.receive(new_id, ack)[0], 'same_result')
        self.assertEqual(self.revision(session), revision + 1)
        path = '/sessions/' + session['session_id']
        body = dict(self.review, snapshot_id=session['snapshot_id'], roster_version=session['roster_version'],
                    recognition_result_id=doc['payload']['result_id'], expected_revision=revision + 1)
        status, review = self.request('POST', 'attendance', path + '/reviews', bearer, body, key='review-consumer')
        self.assertEqual(status, 201)
        self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', bearer,
                                      self.final_body(review), key='final-consumer')[0], 201)
        status, csv_before = self.request('GET', 'attendance', path + '/export', bearer)
        self.assertEqual(status, 200)
        expected = {row['student_id']: row['status'] for row in self.review['decisions']}
        self.assertEqual([tuple(line.split(',')) for line in csv_before.splitlines()],
                         [('student_id', 'student_name', 'status')]
                         + [(row['student_id'], row['student_name'], expected[row['student_id']])
                            for row in self.roster['students']])
        final_revision = self.revision(session)
        new_id['event_id'] += '-final'
        self.assertEqual(self.receive(new_id, ack)[0], 'protected')
        self.assertEqual(self.revision(session), final_revision)
        self.assertEqual(self.request('GET', 'attendance', path + '/export', bearer), (200, csv_before))

    def test_late_result_does_not_change_selected_photo(self):
        bearer, session, doc = self.make_case('consumer-stale')
        self.assertEqual(self.upload(bearer, session['session_id'], 'consumer-replacement')[0], 201)
        before = self.revision(session)
        result, publish = self.receive(doc, Mock())
        self.assertEqual(result, 'dlq')
        publish.assert_called_once()
        self.assertEqual(self.revision(session), before)

    def test_receipts_are_append_only_for_attendance_role(self):
        import psycopg

        _, _session, doc = self.make_case('receipt-grants')
        self.assertEqual(self.receive(doc, Mock())[0], 'applied')
        for statement in ('UPDATE attendance.recognition_event_receipts SET outcome=outcome',
                          'DELETE FROM attendance.recognition_event_receipts',
                          'TRUNCATE attendance.recognition_event_receipts'):
            with self.subTest(statement=statement):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with as_role(self.connect)() as db:
                        db.execute(statement)


if __name__ == '__main__':
    unittest.main()
