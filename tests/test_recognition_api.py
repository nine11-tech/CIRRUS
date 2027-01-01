"""Recognition reads use current trusted bindings and module grants over real HTTP."""
from copy import deepcopy
import http.client
import threading
import unittest

from services.auth.policy import Identity
from services.recognition.api import APIError, recognition_server
from services.recognition.worker import _stable_id

BASE = {'session_id': 'synthetic-session', 'photo_id': 'synthetic-photo',
        'snapshot_id': 'synthetic-roster', 'roster_version': 1, 'correlation_id': 'original-upload'}
JOB = dict(BASE, job_id=_stable_id('job', 'synthetic-photo'),
           result_id=_stable_id('result', 'synthetic-photo'), status='incomplete')
RESULT = dict(BASE, job_id=JOB['job_id'], result_id=JOB['result_id'], outcome='incomplete',
              detections=[{'detection_id': 'face-0', 'assessment': 'unknown', 'candidates': []}])


class Validator:
    def __init__(self):
        self.permission = True
        self.revoked = False
        self.subject, self.roles, self.human = 'teacher', frozenset({'teacher'}), True

    def validate(self, credential):
        if self.revoked or credential != 'synthetic-bearer':
            return None
        return Identity(self.subject, 'project', self.roles, self.human,
                        module_permissions={'module': frozenset({'recognition.read'}) if self.permission else frozenset()})


class Repository:
    def __init__(self):
        self.job = deepcopy(JOB)
        self.result = deepcopy(RESULT)

    def discover(self, session, photo):
        return self.job

    def get(self, kind, key):
        doc = self.job if kind.startswith('/jobs') else self.result
        return doc if doc and key in (doc.get('job_id'), doc.get('result_id')) else None


class Binding:
    def __init__(self):
        self.doc = dict(BASE, module_id='module', owner_id='teacher')
        self.unavailable = False

    def resolve(self, session, photo, correlation):
        if self.unavailable:
            raise RuntimeError('secret must not be exposed')
        if session != BASE['session_id'] or photo != BASE['photo_id']:
            raise APIError(404)
        return self.doc


class RecognitionAPITests(unittest.TestCase):
    def setUp(self):
        self.validator, self.repository, self.bindings = Validator(), Repository(), Binding()
        self.server = recognition_server(('127.0.0.1', 0), token_validator=self.validator,
                                         repository=self.repository, bindings=self.bindings, project_id='project')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def get(self, path, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        connection.request('GET', '/api/v1/recognition' + path,
                           headers=headers or {'Authorization': 'Bearer synthetic-bearer', 'X-Correlation-ID': 'poll-request'})
        response = connection.getresponse()
        raw = response.read()
        result = response.status, __import__('json').loads(raw), dict(response.getheaders())
        connection.close()
        return result

    def test_all_reads_preserve_upload_binding_and_echo_poll_correlation(self):
        for path in ('/jobs?session_id=synthetic-session&photo_id=synthetic-photo',
                     '/jobs/' + JOB['job_id'], '/results/' + JOB['result_id']):
            status, document, headers = self.get(path)
            self.assertEqual(status, 200)
            item = document['items'][0] if 'items' in document else document
            self.assertEqual(item['correlation_id'], 'original-upload')
            self.assertEqual(headers['X-Correlation-ID'], 'poll-request')
            self.assertEqual(headers['Cache-Control'], 'no-store')

    def test_empty_discovery_is_only_for_authorized_verified_photo(self):
        self.repository.job = None
        self.assertEqual(self.get('/jobs?session_id=synthetic-session&photo_id=synthetic-photo')[:2], (200, {'items': []}))
        self.assertEqual(self.get('/jobs?session_id=synthetic-session&photo_id=absent')[0], 404)
        self.validator.permission = False
        self.assertEqual(self.get('/jobs?session_id=synthetic-session&photo_id=synthetic-photo')[0], 403)

    def test_revoked_wrong_scope_and_unavailable_never_return_candidates(self):
        path = '/results/' + JOB['result_id']
        self.validator.revoked = True
        self.assertEqual(self.get(path)[0], 401)
        self.validator.revoked = False
        self.bindings.doc['module_id'] = 'different-module'
        self.assertEqual(self.get(path)[0], 403)
        self.bindings.unavailable = True
        status, body, _ = self.get(path)
        self.assertEqual(status, 503)
        self.assertNotIn('secret', str(body))

    def test_invalid_query_headers_duplicates_and_binding_drift_rejected(self):
        for path in ('/jobs', '/jobs?session_id=synthetic-session&photo_id=synthetic-photo&photo_id=other',
                     '/jobs?session_id=synthetic-session&photo_id=synthetic-photo&extra=x'):
            self.assertEqual(self.get(path)[0], 400)
        self.assertEqual(self.get('/jobs/' + JOB['job_id'], {'Authorization': 'Bearer synthetic-bearer'})[0], 400)
        self.repository.job['snapshot_id'] = 'other-snapshot'
        self.assertEqual(self.get('/jobs/' + JOB['job_id'])[0], 409)

    def test_malformed_results_cannot_leak_extra_fields_or_duplicate_detections(self):
        path = '/results/' + JOB['result_id']
        self.repository.result['embedding'] = [0.1]
        self.assertEqual(self.get(path)[0], 503)
        del self.repository.result['embedding']
        self.repository.result['detections'] *= 2
        self.assertEqual(self.get(path)[0], 503)

    READS = ('/jobs?session_id=synthetic-session&photo_id=synthetic-photo',
             '/jobs/' + JOB['job_id'], '/results/' + JOB['result_id'])

    def test_another_teacher_of_the_same_module_is_refused(self):
        # #198: module rights are not enough; a teacher reads only the sessions they created.
        self.validator.subject = 'other-teacher'
        for path in self.READS:
            status, body, _ = self.get(path)
            self.assertEqual(status, 403, path)
            self.assertNotIn('items', body)
            self.assertNotIn('detections', body)

    def test_a_teacher_is_refused_when_the_owner_is_unknown(self):
        for owner in (None, ''):
            self.bindings.doc['owner_id'] = owner
            for path in self.READS:
                self.assertEqual(self.get(path)[0], 403, (owner, path))

    def test_the_attendance_service_still_reads_for_reconciliation(self):
        # A service identity (worker, not human) keeps module-level reads, whoever owns the session.
        self.validator.subject, self.validator.roles, self.validator.human = (
            'attendance-service', frozenset({'worker'}), False)
        self.bindings.doc['owner_id'] = 'some-teacher'
        for path in self.READS:
            self.assertEqual(self.get(path)[0], 200, path)
        self.validator.permission = False
        self.assertEqual(self.get(self.READS[2])[0], 403)

    def test_an_admin_without_the_teacher_role_keeps_module_reads(self):
        # Same as Attendance's owns(): only the teacher role is bound to the owner.
        self.validator.subject, self.validator.roles = 'module-admin', frozenset({'admin'})
        self.bindings.doc['owner_id'] = 'some-teacher'
        for path in self.READS:
            self.assertEqual(self.get(path)[0], 200, path)
        self.validator.roles = frozenset({'admin', 'teacher'})
        self.assertEqual(self.get(self.READS[2])[0], 403)
