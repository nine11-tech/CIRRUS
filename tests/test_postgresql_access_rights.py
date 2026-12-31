"""Full path with real validators: one Keystone login to the exported CSV.

Every service here is the real HTTP service with its own factory from
services.auth.keystone. One synthetic Keystone answers all of them over verified TLS.
Stand-ins: Keystone itself, the Swift writer, and the recognition worker's output.
"""
from contextlib import closing
from hashlib import md5
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import ssl
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from infrastructure.swift.http_adapter import WireObjectRef
from scripts.checks import contracts
from scripts.checks.postgresql import TemporaryPostgres
from services.attendance import http as attendance_http, runtime_store
from services.attendance.clients import Dependencies, RestClient
from services.attendance.photos import PhotoUploadService
from services.auth import keystone as validators
from services.auth.http import auth_server, single_module
from services.auth.service_token import service_token_provider
from services.recognition import __main__ as recognition_main
from services.recognition.api import recognition_server
from services.recognition.bindings import AttendanceBindings
from services.recognition.read_store import PostgresResults
from services.recognition.worker import RecognitionOutput, _stable_id
from services.students import store as students_store
from services.students.http import students_server
from tests.integration import checkpoint1_swift
from tests.keystone_fixtures import (ADMINISTRATOR, GROUP, MODULE, PROJECT, TEACHER, FakeKeystone, environment,
                                     private_json, service_map)
from tests.test_attendance_service import fixtures
from tests.test_attendance_upload import IMAGE, multipart

TRACE = 'synthetic-access-trace'
MAP = 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE'
OUTBOUND = 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE'


class Writer:
    def upload(self, **kwargs):
        digest = md5(kwargs['content'], usedforsecurity=False).hexdigest()
        return SimpleNamespace(ref=WireObjectRef(kwargs['container'], kwargs['object_id'], digest),
                               delete_at=kwargs['delete_at'])


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class AccessRightsFixture(unittest.TestCase):
    """The running services, one Keystone and the seeded roster. No test of its own."""

    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres()
        cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        from psycopg.conninfo import make_conninfo
        cls.dsn = make_conninfo(**{name: cls.cluster.env[pg] for name, pg in (
            ('host', 'PGHOST'), ('port', 'PGPORT'), ('user', 'PGUSER'), ('dbname', 'PGDATABASE'))})
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = folder.name
        cls.ca, server = checkpoint1_swift.make_tls(folder.name)
        cls.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.tls.load_cert_chain(str(server / 'server.crt'), str(server / 'server.key'))
        cls.connect = staticmethod(runtime_store.postgres_connector(cls.dsn))
        # A seed is enough here. tests/test_postgresql_roster_admin.py loads the roster as a cirrus-admin.
        cls.roster, _result, cls.review = fixtures()
        with students_store.postgres_connector(cls.dsn)() as db:
            db.execute('SELECT students.bind_verified_actor(%s, %s)', ('synthetic-seed', TRACE))
            students_store.create_module(db, {'module_id': MODULE, 'module_name': 'Synthetic Module'})
            for row in cls.roster['students']:
                students_store.create_student(db, row)
                students_store.set_enrollment(db, MODULE, row['student_id'], 'enrolled')
            students_store.import_snapshot(db, MODULE, {
                'source_id': 'synthetic-source', 'expected_roster_version': 0,
                'students': cls.roster['students']}, 'synthetic-seed', TRACE)

    def serve(self, server, *, tls=False):
        if tls:
            server.socket = self.tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def setUp(self):
        self.keystone = keystone = FakeKeystone()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self):
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                reply = keystone.handle(self.command, self.path.removeprefix('/v3'), dict(self.headers), body)
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(reply.body)))
                self.end_headers()
                self.wfile.write(reply.body)

            do_GET = do_POST = answer

        port = self.serve(ThreadingHTTPServer(('127.0.0.1', 0), Handler), tls=True)
        for application in (keystone.validation, keystone.attendance_service, keystone.recognition_service):
            application['auth_url'] = f'https://127.0.0.1:{port}/v3'
        self.uploads = PhotoUploadService(
            connect=self.connect, writer=Writer(), project_id=PROJECT, container='synthetic-private',
            max_photo_bytes=1024 * 1024, retention_seconds=3600)
        self.ports = {}
        shared = {MAP: private_json(self.folder, 'services.json', service_map()), 'cafile': str(self.ca)}
        with environment(self.folder, keystone, **shared):
            self.ports['auth'] = self.serve(auth_server(
                ('127.0.0.1', 0), validators.auth_validator(), single_module(PROJECT, MODULE)))
            self.ports['students'] = self.serve(students_server(
                ('127.0.0.1', 0), students_store.postgres_connector(self.dsn), validators.students_validator(),
                project_id=PROJECT))
        # Attendance and Recognition call each other, so reserve Recognition's address first.
        self.links = SimpleNamespace(current_roster=None, result=None)
        outbound = private_json(self.folder, 'attendance-service.json', keystone.attendance_service)
        with environment(self.folder, keystone, **shared, **{OUTBOUND: outbound}):
            self.ports['attendance'] = self.serve(attendance_http.attendance_server(
                ('127.0.0.1', 0), self.connect, validators.live_attendance_validator(), self.links,
                upload_service=self.uploads, project_id=PROJECT), tls=True)
            attendance_bearer = service_token_provider(PROJECT)
        outbound = private_json(self.folder, 'recognition-service.json', keystone.recognition_service)
        self.results = PostgresResults(lambda: __import__('psycopg').connect(self.dsn))
        with environment(self.folder, keystone, **shared, **{OUTBOUND: outbound}):
            bindings = AttendanceBindings(f"https://127.0.0.1:{self.ports['attendance']}/api/v1/attendance",
                                          cafile=str(self.ca), bearer_source=recognition_main.attendance_bearer(PROJECT))
            self.ports['recognition'] = self.serve(recognition_server(
                ('127.0.0.1', 0), token_validator=validators.recognition_validator(), repository=self.results,
                bindings=bindings, project_id=PROJECT))
        real = Dependencies(*(RestClient(f'http://127.0.0.1:{self.ports[name]}/api/v1/{name}', attendance_bearer,
                                         synthetic_http=True) for name in ('students', 'recognition')))
        self.links.current_roster, self.links.result = real.current_roster, real.result

    def request(self, method, service, path, bearer, body=None, *, key=None, media='application/json'):
        headers = {'Authorization': 'Bearer ' + bearer, 'X-Correlation-ID': TRACE}
        if method != 'GET':
            headers['Idempotency-Key'] = key or 'synthetic-key'
        if body is not None:
            headers['Content-Type'] = media
            body = body if isinstance(body, bytes) else json.dumps(body)
        address = ('127.0.0.1', self.ports[service])
        connection = (HTTPSConnection(*address, timeout=20, context=ssl.create_default_context(cafile=str(self.ca)))
                      if service == 'attendance' else HTTPConnection(*address, timeout=20))
        with closing(connection):
            connection.request(method, f'/api/v1/{service}{path}', body, headers)
            response = connection.getresponse()
            data = response.read()
            is_csv = response.getheader('Content-Type').startswith('text/csv')
            return response.status, data.decode() if is_csv else json.loads(data)

    def create(self, bearer, key='create'):
        status, roster = self.request('GET', 'students', f'/modules/{MODULE}/rosters/current', bearer)
        self.assertEqual(status, 200, roster)
        body = {name: roster[name] for name in ('module_id', 'snapshot_id', 'roster_version')}
        status, session = self.request('POST', 'attendance', '/sessions', bearer, body, key=key)
        self.assertEqual(status, 201, session)
        return session

    def upload(self, bearer, session_id, key='upload'):
        media, body = multipart(('Content-Disposition: form-data; name="file"; filename="synthetic.png"\r\n'
                                 'Content-Type: image/png', IMAGE))
        # Pixel decoding is not under test and needs the image wheels.
        with patch('services.attendance.photos.decode_photo'):
            return self.request('POST', 'attendance', f'/sessions/{session_id}/photos', bearer, body, key=key, media=media)

    def recognize(self, session, photo_id):
        """What the recognition worker commits for one photo.stored event."""
        payload = {'photo_id': photo_id, **{name: session[name] for name in ('session_id', 'snapshot_id', 'roster_version')}}
        self.results.save({'payload': payload, 'correlation_id': TRACE},
                          RecognitionOutput('completed', fixtures()[1]['detections']))
        return _stable_id('result', photo_id)

    def recognized(self, bearer, key):
        """A session with a stored photo and its recognition result."""
        session = self.create(bearer, 'create-' + key)
        status, photo = self.upload(bearer, session['session_id'], 'upload-' + key)
        self.assertEqual(status, 201, photo)
        return session, photo['photo_id'], self.recognize(session, photo['photo_id'])

    def reviewed(self, bearer, key):
        session, _photo, result = self.recognized(bearer, key)
        path = '/sessions/' + session['session_id']
        status, state = self.request('POST', 'attendance', path + '/reconciliations', bearer,
                                     {'recognition_result_id': result, 'expected_revision': 2}, key='reconcile')
        self.assertEqual(status, 200, state)
        body = dict(self.review, snapshot_id=session['snapshot_id'], roster_version=session['roster_version'],
                    recognition_result_id=result, expected_revision=state['revision'])
        status, review = self.request('POST', 'attendance', path + '/reviews', bearer, body, key='review')
        self.assertEqual(status, 201, review)
        return path, review

    @staticmethod
    def final_body(review):
        return {'review_id': review['review_id'], 'expected_revision': review['revision'],
                'reason': 'Synthetic explicit finalization'}


class AccessRightsTests(AccessRightsFixture):
    def test_login_to_csv(self):
        bearer = self.keystone.login()
        status, me = self.request('GET', 'auth', '/me', bearer)
        self.assertEqual((status, me['subject_id'], me['module_ids'], me['roles']), (200, TEACHER, [MODULE], ['teacher']))
        self.assertEqual(self.request('POST', 'auth', '/access-checks', bearer,
                                      {'module_id': MODULE, 'action': 'attendance.finalize'}), (200, {'allowed': True}))
        self.assertEqual(self.request('GET', 'students', '/modules', bearer)[1]['items'],
                         [{'module_id': MODULE, 'module_name': 'Synthetic Module'}])

        session, photo_id, result_id = self.recognized(bearer, 'full')
        path = '/sessions/' + session['session_id']
        status, jobs = self.request('GET', 'recognition',
                                    f"/jobs?session_id={session['session_id']}&photo_id={photo_id}", bearer)
        self.assertEqual((status, jobs['items'][0]['result_id']), (200, result_id))
        self.assertEqual(self.request('GET', 'recognition', '/jobs/' + jobs['items'][0]['job_id'], bearer)[0], 200)
        self.assertEqual(self.request('GET', 'recognition', '/results/' + result_id, bearer)[0], 200)

        status, state = self.request('POST', 'attendance', path + '/reconciliations', bearer,
                                     {'recognition_result_id': result_id, 'expected_revision': 2}, key='reconcile')
        self.assertEqual((status, state['state']), (200, 'review_required'))
        status, proposal = self.request('GET', 'attendance', path + '/reconciliation', bearer)
        self.assertEqual((status, len(proposal['rows'])), (200, 6))
        body = dict(self.review, snapshot_id=session['snapshot_id'], roster_version=session['roster_version'],
                    recognition_result_id=result_id, expected_revision=state['revision'])
        status, draft = self.request('PUT', 'attendance', path + '/review-draft', bearer, body, key='draft')
        self.assertEqual((status, draft['state']), (200, 'draft'))
        body['expected_revision'] = draft['current_revision']
        status, review = self.request('POST', 'attendance', path + '/reviews', bearer, body, key='review')
        self.assertEqual((status, review['reviewer_id']), (201, TEACHER))
        status, final = self.request('POST', 'attendance', path + '/finalizations', bearer,
                                     self.final_body(review), key='final')
        self.assertEqual((status, final['finalized_by']), (201, TEACHER))
        status, text = self.request('GET', 'attendance', path + '/export', bearer)
        self.assertEqual(status, 200)
        expected = {row['student_id']: row['status'] for row in self.review['decisions']}
        self.assertEqual([tuple(line.split(',')) for line in text.splitlines()],
                         [('student_id', 'student_name', 'status')]
                         + [(row['student_id'], row['student_name'], expected[row['student_id']])
                            for row in self.roster['students']])

    def test_removing_the_teacher_stops_the_next_request(self):
        bearer = self.keystone.login()
        path = '/sessions/' + self.create(bearer, 'create-removed')['session_id']
        self.assertEqual(self.request('GET', 'attendance', path, bearer)[0], 200)
        self.keystone.memberships[TEACHER] = set()
        self.assertEqual(self.request('GET', 'attendance', path, bearer)[0], 403)
        self.assertEqual(self.request('GET', 'students', f'/modules/{MODULE}/rosters/current', bearer)[0], 403)
        self.assertEqual(self.request('GET', 'auth', '/me', bearer)[0], 403)
        self.keystone.memberships[TEACHER] = {GROUP}
        self.keystone.tokens[bearer].revoked = True
        for service, target in (('attendance', path), ('students', '/modules'), ('auth', '/me')):
            self.assertEqual(self.request('GET', service, target, bearer)[0], 401)

    def test_service_bearers_cannot_act_as_a_teacher_over_http(self):
        bearer = self.keystone.login()
        path, review = self.reviewed(bearer, 'services')
        for name in ('synthetic-attendance-service', 'synthetic-recognition-service'):
            service = self.keystone.service_token(name)
            with self.subTest(identity=name):
                self.assertEqual(self.request('POST', 'attendance', path + '/finalizations', service,
                                              self.final_body(review), key='service-final')[0], 403)
                self.assertEqual(self.request('GET', 'attendance', path + '/export', service)[0], 403)
                self.assertEqual(self.upload(service, path.split('/')[-1], 'service-upload')[0], 403)
                self.assertEqual(self.request('GET', 'auth', '/me', service)[0], 403)
        validation = self.keystone.token('synthetic-validation', project='service-project', roles=('service',),
                                         methods=('application_credential',))
        for service, target in (('attendance', path), ('students', '/modules'), ('auth', '/me')):
            self.assertEqual(self.request('GET', service, target, validation)[0], 403)

    def test_a_roster_administrator_opens_nothing_outside_students(self):
        path, review = self.reviewed(self.keystone.login(), 'administrator')
        session_id = path.split('/')[-1]
        session, photo_id, result_id = self.recognized(self.keystone.login(), 'administrator-read')
        job = self.request('GET', 'recognition', f"/jobs?session_id={session['session_id']}&photo_id={photo_id}",
                           self.keystone.login())[1]['items'][0]['job_id']
        self.keystone.add_administrator()
        bearer = self.keystone.login(ADMINISTRATOR)
        self.assertEqual(self.request('GET', 'students', f'/modules/{MODULE}/rosters/current', bearer)[0], 200)
        reviewed = dict(self.review, snapshot_id=session['snapshot_id'], roster_version=session['roster_version'],
                        recognition_result_id=result_id, expected_revision=3)
        bodies = {
            'createAttendanceSession': {name: session[name] for name in ('module_id', 'snapshot_id', 'roster_version')},
            'reconcileAttendance': {'recognition_result_id': result_id, 'expected_revision': 2},
            'saveAttendanceReviewDraft': reviewed, 'reviewAttendance': reviewed,
            'finalizeAttendance': self.final_body(review)}
        called = set()
        for target, methods in contracts.http_spec('attendance')['paths'].items():
            for method, operation in methods.items():
                name = operation['operationId']
                called.add(name)
                with self.subTest(operation=name):
                    if name == 'storeSessionPhoto':
                        self.assertEqual(self.upload(bearer, session_id, 'administrator-upload')[0], 403)
                        continue
                    self.assertEqual(self.request(method.upper(), 'attendance', target.format(session_id=session_id),
                                                  bearer, bodies.get(name), key='administrator')[0], 403)
        self.assertLessEqual(set(bodies), called)
        # POST /jobs is not served over HTTP; its rule is covered in tests/test_keystone_roster_admin.py.
        for target in (f"/jobs?session_id={session['session_id']}&photo_id={photo_id}", '/jobs/' + job,
                       '/results/' + result_id):
            with self.subTest(target=target):
                self.assertEqual(self.request('GET', 'recognition', target, bearer)[0], 403)
        self.assertEqual(self.request('GET', 'auth', '/me', bearer)[0], 403)
        self.assertEqual(self.request('POST', 'auth', '/access-checks', bearer,
                                      {'module_id': MODULE, 'action': 'students.manage'})[0], 403)

    def test_keystone_calls_per_request_stay_bounded(self):
        """The UI gives a job read 5 s, so the number of calls in a row matters."""
        bearer = self.keystone.login()
        path, review = self.reviewed(bearer, 'counts')     # every service has its own token now
        session, _photo, result_id = self.recognized(bearer, 'counted')

        def count(*args, **kwargs):
            before = len(self.keystone.calls)
            status = self.request(*args, **kwargs)[0]
            self.assertIn(status, (200, 201))
            return len(self.keystone.calls) - before

        # Teacher check: 4 calls. Service check: 1. A recognition read adds two Attendance reads.
        self.assertEqual(count('GET', 'recognition', '/results/' + result_id, bearer), 6)
        self.assertEqual(count('POST', 'attendance', f"/sessions/{session['session_id']}/reconciliations", bearer,
                               {'recognition_result_id': result_id, 'expected_revision': 2}, key='counted'), 7)
        self.assertEqual(count('POST', 'attendance', path + '/finalizations', bearer, self.final_body(review),
                               key='counted-final'), 4)


if __name__ == '__main__':
    unittest.main()
