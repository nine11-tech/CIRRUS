"""Owner rule: a teacher acts only on the sessions they created. Real validators and PostgreSQL."""
import unittest
from unittest.mock import patch

from services.attendance import runtime_store
from tests import test_postgresql_access_rights as fixture
from tests.keystone_fixtures import GROUP, SECOND_TEACHER


class SessionOwnerTests(fixture.AccessRightsFixture):
    """Two teachers of the same module: only the one who created the session may act on it."""

    def setUp(self):
        super().setUp()
        self.keystone.add_user(SECOND_TEACHER, roles=['teacher'], groups=[GROUP])
        self.owner, self.other = self.keystone.login(), self.keystone.login(SECOND_TEACHER)
        self.assertNotEqual(self.owner, self.other)

    def database(self):
        """Every row Attendance owns, so any effect at all is visible."""
        with self.connect() as db:
            tables = [row['tablename'] for row in db.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='attendance' ORDER BY tablename").fetchall()]
            self.assertIn('audit_log', tables)
            return {table: sorted(map(repr, db.execute('SELECT * FROM attendance.' + table).fetchall()))
                    for table in tables}

    def assert_refused(self, session_id, requests):
        before = self.database()
        for label, call in requests.items():
            with self.subTest(request=label):
                status, body = call()
                self.assertEqual((status, body['code']), (403, 'forbidden'))
        self.assertEqual(self.upload(self.other, session_id)[0], 403)
        self.assertEqual(self.database(), before)

    def requests(self, path, bodies, keys=None):
        keys = keys or {}

        def send(method, target, name):
            return lambda: self.request(method, 'attendance', path + target, self.other, bodies.get(name),
                                        key=keys.get(name, 'other-' + (name or 'read')))
        return {
            'reconcile': send('POST', '/reconciliations', 'reconcile'), 'draft': send('PUT', '/review-draft', 'review'),
            'review': send('POST', '/reviews', 'review'), 'finalize': send('POST', '/finalizations', 'finalize'),
            'session': send('GET', '', None), 'photos': send('GET', '/photos', None),
            'proposal': send('GET', '/reconciliation', None), 'current review': send('GET', '/review', None),
            'finalization': send('GET', '/finalization', None), 'export': send('GET', '/export', None),
        }

    def test_another_teacher_of_the_module_is_refused_everywhere(self):
        session, _photo, result = self.recognized(self.owner, 'owned')
        path = '/sessions/' + session['session_id']
        review = dict(self.review, snapshot_id=session['snapshot_id'], roster_version=1, recognition_result_id=result)
        reconcile = {'recognition_result_id': result, 'expected_revision': 2}
        # Correct bodies at every state, so only the owner rule can refuse them.
        self.assert_refused(session['session_id'], self.requests(path, {
            'reconcile': reconcile, 'review': dict(review, expected_revision=2),
            'finalize': {'review_id': 'unknown', 'expected_revision': 2, 'reason': 'Synthetic'}}))
        self.assertEqual(self.request('POST', 'attendance', path + '/reconciliations', self.owner, reconcile, key='mine')[0], 200)
        status, done = self.request('POST', 'attendance', path + '/reviews', self.owner,
                                    dict(review, expected_revision=3), key='mine')
        self.assertEqual(status, 201)
        self.assert_refused(session['session_id'], self.requests(path, {
            'reconcile': dict(reconcile, expected_revision=4), 'review': dict(review, expected_revision=4),
            'finalize': self.final_body(done)}))
        self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', self.owner,
                                      self.final_body(done), key='mine')[0], 201)

    def test_a_finalized_session_looks_the_same_to_a_stranger(self):
        path, review = self.reviewed(self.owner, 'final')
        body = self.final_body(review)
        self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', self.owner, body, key='mine')[0], 201)
        session_id = path.split('/')[-1]
        # The owner learns that it is finalized. The other teacher only gets 403.
        self.assertEqual(self.upload(self.owner, session_id, 'late')[0], 409)
        self.assert_refused(session_id, self.requests(path, {
            'reconcile': {'recognition_result_id': 'unknown', 'expected_revision': 1},
            'review': dict(self.review, recognition_result_id='unknown', expected_revision=1), 'finalize': body}))
        self.keystone.memberships[SECOND_TEACHER] = set()
        self.assertEqual(self.upload(self.other, session_id)[0], 403)

    def test_the_owners_idempotency_keys_are_no_way_in(self):
        path, review = self.reviewed(self.owner, 'keys')
        body = self.final_body(review)
        self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', self.owner, body, key='final')[0], 201)
        with self.connect() as db:
            result = db.execute('SELECT current_result_id FROM attendance.sessions WHERE session_id=%s',
                                (path.split('/')[-1],)).fetchone()['current_result_id']
            snapshot = db.execute('SELECT snapshot_id FROM attendance.sessions WHERE session_id=%s',
                                  (path.split('/')[-1],)).fetchone()['snapshot_id']
        bodies = {'finalize': body, 'reconcile': {'recognition_result_id': result, 'expected_revision': 2},
                  'review': dict(self.review, snapshot_id=snapshot, roster_version=1, recognition_result_id=result,
                                 expected_revision=3)}
        keys = {'finalize': 'final', 'reconcile': 'reconcile', 'review': 'review'}
        self.assert_refused(path.split('/')[-1], self.requests(path, bodies, keys))
        self.assertEqual(self.upload(self.other, path.split('/')[-1], 'upload-keys')[0], 403)
        # The owner's own replays still work.
        self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', self.owner, body, key='final')[0], 201)

    def test_each_teacher_works_on_their_own_session(self):
        for bearer, key in ((self.owner, 'first'), (self.other, 'second')):
            path, review = self.reviewed(bearer, key)
            self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', bearer,
                                          self.final_body(review), key='final')[0], 201)
            self.assertEqual(self.request('GET', 'attendance', path + '/export', bearer)[0], 200)

    def test_services_still_read_a_teachers_session(self):
        session, _photo, result = self.recognized(self.owner, 'service-read')
        path = '/sessions/' + session['session_id']
        service = self.keystone.service_token('synthetic-recognition-service')
        for target in ('', '/photos'):
            self.assertEqual(self.request('GET', 'attendance', path + target, service)[0], 200)
        # #198: the owner goes to services only, never to a teacher.
        status, seen_by_service = self.request('GET', 'attendance', path, service)
        self.assertEqual(status, 200)
        self.assertTrue(seen_by_service['owner_id'])
        status, seen_by_owner = self.request('GET', 'attendance', path, self.owner)
        self.assertEqual(status, 200)
        self.assertNotIn('owner_id', seen_by_owner)
        # #198: Recognition now applies the same owner rule as Attendance.
        self.assertEqual(self.request('GET', 'recognition', '/results/' + result, self.owner)[0], 200)
        status, body = self.request('GET', 'recognition', '/results/' + result, self.other)
        self.assertEqual((status, body['code']), (403, 'forbidden'))
        self.assertNotIn('detections', body)

    def test_reconcile_checks_the_owner_again_after_the_recognition_call(self):
        session, _photo, result = self.recognized(self.owner, 'recheck')
        path = '/sessions/' + session['session_id']
        # First check passes, second fails. Recognition's own reads of the session are not counted.
        answers = iter((True, False))
        with patch.object(runtime_store, 'owns',
                          side_effect=lambda identity, _s: not identity.human or next(answers)):
            self.assertEqual(self.request('POST', 'attendance', path + '/reconciliations', self.owner,
                                          {'recognition_result_id': result, 'expected_revision': 2}, key='recheck')[0], 403)
        with self.connect() as db:
            self.assertIsNone(db.execute('SELECT current_result_id FROM attendance.sessions WHERE session_id=%s',
                                         (session['session_id'],)).fetchone()['current_result_id'])


if __name__ == '__main__':
    unittest.main()
