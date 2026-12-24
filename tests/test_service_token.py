"""The outbound service bearer: renewed in memory, checked, and never exposed."""
from datetime import datetime, timedelta, timezone
import io
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from services.auth.keystone import IdentityUnavailable
from services.auth.service_token import ServiceTokenProvider, service_token_provider
from services.recognition import __main__ as recognition
from services.recognition.bindings import AttendanceBindings
from tests.keystone_fixtures import PROJECT, RECOGNITION_SERVICE, FakeKeystone, Reply, private_json

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
ISSUE = ('POST', '/auth/tokens')


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.keystone = FakeKeystone(start=START)

    def provider(self, credential=None, project=PROJECT):
        return ServiceTokenProvider(credential or self.keystone.recognition_service, cafile='synthetic-ca',
                                    project_id=project, opener=self.keystone, clock=self.keystone.clock)

    def test_reuses_a_valid_token_and_renews_near_expiry(self):
        provider = self.provider()
        first = provider()
        self.assertEqual(self.keystone.tokens[first].subject, RECOGNITION_SERVICE)
        self.keystone.advance(minutes=58)
        self.assertEqual(provider(), first)
        self.keystone.advance(minutes=1, seconds=30)
        second = provider()
        self.assertNotEqual(second, first)
        self.assertGreater(self.keystone.tokens[second].expires_at, self.keystone.clock() + timedelta(minutes=59))
        self.assertEqual(self.keystone.calls, [ISSUE] * 2)

    def test_parallel_callers_cause_one_refresh(self):
        provider, release = self.provider(), threading.Event()
        self.keystone.fault = lambda *_: release.wait(5) and None
        results, threads = [], []
        for _ in range(8):
            threads.append(threading.Thread(target=lambda: results.append(provider())))
            threads[-1].start()
        release.set()
        for thread in threads:
            thread.join()
        self.assertEqual((len(results), len(set(results))), (8, 1))
        self.assertEqual(self.keystone.calls, [ISSUE])

    def test_callers_waiting_on_a_failed_refresh_fail_with_it(self):
        provider, entered, release = self.provider(), threading.Event(), threading.Event()

        def fault(*_):
            entered.set()
            release.wait(5)
            return TimeoutError('synthetic detail')

        self.keystone.fault = fault
        errors, arrived = [], threading.Semaphore(0)

        def call():
            arrived.release()
            try:
                provider()
            except IdentityUnavailable as error:
                errors.append(error)

        threads = [threading.Thread(target=call)]
        threads[0].start()
        self.assertTrue(entered.wait(5))
        for _ in range(4):
            threads.append(threading.Thread(target=call))
            threads[-1].start()
        for _ in threads:
            arrived.acquire()
        # The waiters are past `arrived`; give them time to reach the lock before the failure.
        threading.Event().wait(0.2)
        release.set()
        for thread in threads:
            thread.join()
        self.assertEqual((len(errors), self.keystone.calls), (5, [ISSUE]))
        # The failure is not remembered: the next request tries again.
        self.keystone.fault = None
        self.assertTrue(provider())

    def test_every_failure_is_an_error_without_fallback_or_leak(self):
        good = self.keystone.recognition_service
        document = self.keystone._document
        # Valid long after the provider's own token, so each case fails for its own reason only.
        record = self.keystone.tokens[self.keystone.service_token(RECOGNITION_SERVICE, lifetime=timedelta(days=365))]
        issued = {'X-Subject-Token': 'synthetic-issued-bearer'}

        def changed(**changes):
            return Reply(201, document(type(record)(**{**vars(record), **changes})), issued)

        faults = {
            '401': Reply(401), '403': Reply(403), '500': Reply(500), '200': Reply(200, document(record), issued),
            'redirect': Reply(302, headers={'Location': 'https://identity.example/v3/steal'}),
            'timeout': TimeoutError('synthetic-issued-bearer'), 'json': Reply(201, b'{', issued),
            'duplicate field': Reply(201, b'{"token":1,"token":2}', issued),
            'too large': Reply(201, b' ' * (1024 * 1024 + 1), issued),
            'no bearer': Reply(201, document(record)),
            'bearer with newline': Reply(201, document(record), {'X-Subject-Token': 'a\r\nb'}),
            'project': changed(project='other-project'), 'method': changed(methods=['password']),
            'no role': changed(roles=[]), 'role': changed(roles=['service']),
            'extra role': changed(roles=['worker', 'admin']), 'expired': changed(expires_at=START),
        }
        self.keystone.fault = lambda *_: changed()
        self.assertEqual(self.provider()(), 'synthetic-issued-bearer')   # the unchanged reply is good
        output = io.StringIO()
        handler = logging.StreamHandler(output)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        for label, outcome in faults.items():
            provider = self.provider()
            self.keystone.fault = None
            provider()
            self.keystone.advance(hours=2)
            self.keystone.fault = lambda *_, outcome=outcome: outcome
            with self.subTest(label=label), self.assertRaises(IdentityUnavailable) as error:
                provider()       # the expired token is never returned instead
            for text in (str(error.exception), repr(provider), output.getvalue()):
                self.assertNotIn('synthetic-issued-bearer', text)
                self.assertNotIn(good['application_credential_secret'], text)
            self.assertIsNone(error.exception.__cause__)

    def test_a_validation_or_wrong_project_credential_cannot_be_used(self):
        for credential, project in ((self.keystone.validation, 'service-project'),
                                    (self.keystone.recognition_service, 'other-project')):
            with self.assertRaises(IdentityUnavailable):
                self.provider(credential, project)()

    @unittest.skipUnless(hasattr(os, 'O_NOFOLLOW'), 'POSIX credential policy')
    def test_factory_reads_one_private_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = private_json(folder, 'service.json', self.keystone.recognition_service)
            settings = {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': path, 'CIRRUS_KEYSTONE_CA_FILE': 'synthetic-ca'}

            def start(**changes):
                with patch.dict(os.environ, {**settings, **changes}, clear=True), \
                        patch('services.auth.keystone.ssl.create_default_context'), \
                        patch('services.auth.keystone.urllib.request.build_opener', return_value=self.keystone):
                    return service_token_provider(PROJECT)

            provider = start()
            provider.clock = self.keystone.clock
            self.assertIn(provider(), self.keystone.tokens)
            Path(folder, 'link').symlink_to(path)
            for changes in ({'CIRRUS_KEYSTONE_CA_FILE': ''}, {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': folder + '/link'},
                            {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': folder + '/missing'}):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    start(**changes)
            Path(path).chmod(0o444)
            with self.assertRaises(ValueError):
                start()


class RecognitionBearerTests(unittest.TestCase):
    """How `python -m services.recognition` picks its bearer for Attendance."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.keystone = FakeKeystone(start=START)
        self.credential = private_json(self.folder, 'service.json', self.keystone.recognition_service)
        self.token_file = private_json(self.folder, 'token', 'synthetic-file-bearer')

    def source(self, **settings):
        with patch.dict(os.environ, {'CIRRUS_KEYSTONE_CA_FILE': 'synthetic-ca', **settings}, clear=True), \
                patch('services.auth.keystone.ssl.create_default_context'), \
                patch('services.auth.keystone.urllib.request.build_opener', return_value=self.keystone):
            return recognition.attendance_bearer(PROJECT)

    def test_exactly_one_source_is_required(self):
        credential = {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': self.credential}
        file = {'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE': self.token_file}
        self.assertIsInstance(self.source(**credential), ServiceTokenProvider)
        self.assertEqual(self.source(**file)(), 'synthetic-file-bearer')
        for settings in ({}, credential | file):
            with self.subTest(settings=sorted(settings)), self.assertRaises(ValueError):
                self.source(**settings)

    def test_recognition_keeps_reading_after_the_first_token_expires(self):
        source = self.source(CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE=self.credential)
        source.clock = self.keystone.clock
        session = {'session_id': 'session', 'module_id': 'module', 'snapshot_id': 'snapshot',
                   'roster_version': 1, 'state': 'draft', 'revision': 1}
        photo = {'photo_id': 'photo', 'session_id': 'session', 'snapshot_id': 'snapshot',
                 'roster_version': 1, 'correlation_id': 'upload', 'state': 'stored'}
        keystone = self.keystone

        class Attendance:
            def open(self, request, timeout):
                live = keystone._live(request.get_header('Authorization').removeprefix('Bearer '))
                if live is None:
                    return Reply(401)
                return Reply(200, {'items': [photo]} if request.full_url.endswith('/photos') else session)

        with patch('services.recognition.bindings.ssl.create_default_context'):
            bindings = AttendanceBindings('https://attendance.example/api/v1/attendance', cafile='synthetic-ca',
                                          bearer_source=source, opener=Attendance())
        self.assertEqual(bindings.resolve('session', 'photo', 'poll')['module_id'], 'module')
        self.keystone.advance(hours=3)
        self.assertEqual(bindings.resolve('session', 'photo', 'poll')['module_id'], 'module')
        self.assertEqual(self.keystone.calls, [ISSUE] * 2)
        # Keystone down once the token is due: an identity error, which the API logs and answers
        # with 503 (test_keystone_failure_logs), not the old token.
        self.keystone.advance(hours=3)
        self.keystone.fault = lambda *_: TimeoutError()
        with self.assertRaises(IdentityUnavailable) as error:
            bindings.resolve('session', 'photo', 'poll')
        self.assertEqual((error.exception.operation, error.exception.outcome), ('service login', 'timeout'))

    def test_the_process_refuses_to_start_without_a_source(self):
        environment = {'PATH': os.environ['PATH'], 'CIRRUS_RECOGNITION_PROJECT_ID': PROJECT,
                       'CIRRUS_ATTENDANCE_BASE_URL': 'https://attendance.example/api/v1/attendance',
                       'CIRRUS_ATTENDANCE_CA_FILE': '/nonexistent'}
        process = subprocess.run([sys.executable, '-B', '-m', 'services.recognition'], env=environment,
                                 cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('Exactly one', process.stderr)


if __name__ == '__main__':
    unittest.main()
