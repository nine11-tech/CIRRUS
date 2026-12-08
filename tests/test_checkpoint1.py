"""S02-19 checkpoint runner, offline: the evidence checks, the configuration rules and the
synthetic photo. The end-to-end run (`make checkpoint1`) needs Docker and a broker."""
import base64
from copy import deepcopy
from hashlib import md5
import importlib.util
import json
import os
from pathlib import Path
import ssl
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('checkpoint1', ROOT / 'tests/integration/checkpoint1.py')
checkpoint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checkpoint)
events = checkpoint.events

ACCOUNT = 'a' * 32
BINDING = checkpoint.make_binding('abc123')
CONTENT = checkpoint.synthetic_png('abc123')
PHOTO_ID = 'photo-abc123'
CORRELATION = 's0219-corr-abc123'
REF = {'container': 'synthetic-private', 'object_id': PHOTO_ID,
       'etag': md5(CONTENT, usedforsecurity=False).hexdigest()}


def stored_record(**changes):
    event = {'event_id': events.new_id(), 'event_type': 'photo.stored', 'schema_version': '1.0.0',
             'correlation_id': CORRELATION, 'occurred_at': events.utc_now(),
             'payload': {**BINDING, 'photo_id': PHOTO_ID, 'object_ref': dict(REF)}}
    for key, value in changes.items():
        (event['payload'] if key in event['payload'] else event)[key] = value
    return events.encode('photo.stored', event)


def result_record(**changes):
    payload = {'result_id': 'r' * 32, 'job_id': 'j' * 32, 'session_id': BINDING['session_id'],
               'snapshot_id': BINDING['snapshot_id'], 'roster_version': BINDING['roster_version'],
               'outcome': 'completed'}
    event = {'event_id': events.new_id(), 'event_type': 'recognition.completed', 'schema_version': '1.0.0',
             'correlation_id': CORRELATION, 'occurred_at': events.utc_now(), 'payload': payload}
    for key, value in changes.items():
        (payload if key in payload else event)[key] = value
    return events.encode('recognition.completed', event)


def event_problems(stored=None, results=None, dlq=()):
    return checkpoint.check_events([stored_record()] if stored is None else stored,
                                   [result_record()] if results is None else results, list(dlq),
                                   photo_id=PHOTO_ID, correlation_id=CORRELATION, binding=BINDING,
                                   content=CONTENT)[1]


def row(**changes):
    return {'photo_id': PHOTO_ID, 'session_id': BINDING['session_id'], **REF, 'correlation_id': CORRELATION,
            **changes}


def reference_problems(rows):
    return checkpoint.check_references(rows, photo_id=PHOTO_ID, session_id=BINDING['session_id'],
                                       object_ref=REF, content=CONTENT)


GOOD_STORAGE = {'exists': True, 'etag': REF['etag'], 'reader_bytes': CONTENT, 'anonymous_status': 401}


class EvidenceTests(unittest.TestCase):
    def assertProblem(self, problems, fragment):
        self.assertTrue(any(fragment in p for p in problems), problems)

    def test_good_evidence_passes(self):
        object_ref, problems = checkpoint.check_events([stored_record()], [result_record()], [], photo_id=PHOTO_ID,
                                                       correlation_id=CORRELATION, binding=BINDING, content=CONTENT)
        self.assertEqual(problems, [])
        self.assertEqual(object_ref, REF)
        self.assertEqual(checkpoint.check_storage(GOOD_STORAGE, CONTENT), [])
        self.assertEqual(reference_problems([row()]), [])
        self.assertEqual(checkpoint.check_offsets({0: 1, 1: None}, {0: 1, 1: 0}), [])

    def test_exactly_one_event_each_way(self):
        self.assertProblem(event_problems(stored=[stored_record(), stored_record()]), '2 photo.stored records')
        self.assertProblem(event_problems(stored=[]), '0 photo.stored records')
        self.assertProblem(event_problems(results=[result_record(), result_record()]),
                           '2 recognition.completed records')
        self.assertProblem(event_problems(results=[]), '0 recognition.completed records')

    def test_dlq_must_be_empty(self):
        self.assertProblem(event_problems(dlq=[(None, b'{}')]), '1 DLQ records')

    def test_correlation_and_binding_must_follow_the_upload(self):
        self.assertProblem(event_problems(stored=[stored_record(correlation_id='other')]),
                           'photo.stored lost the upload correlation ID')
        self.assertProblem(event_problems(results=[result_record(correlation_id='other')]),
                           'recognition.completed lost the upload correlation ID')
        for field, value in (('session_id', 'other-session'), ('snapshot_id', 'other-roster'),
                             ('roster_version', 2)):
            with self.subTest(field=field):
                self.assertProblem(event_problems(results=[result_record(**{field: value})]),
                                   f'recognition.completed {field} differs')
                self.assertProblem(event_problems(stored=[stored_record(**{field: value})]),
                                   f'photo.stored {field} differs')
        self.assertProblem(event_problems(stored=[stored_record(photo_id='photo-other')]), 'photo.stored photo_id')

    def test_photo_stored_key_and_etag(self):
        key, value = stored_record()
        self.assertProblem(event_problems(stored=[(b'other', value)]), 'not keyed by the photo ID')
        self.assertProblem(event_problems(stored=[stored_record(object_ref={**REF, 'etag': '0' * 32})]),
                           'ETag is not the MD5')

    def test_photo_bytes_in_an_event_are_named(self):
        key, value = stored_record()
        for encoded in (CONTENT, base64.b64encode(CONTENT)):
            with self.subTest(encoded=encoded[:8]):
                self.assertProblem(event_problems(stored=[(key, value[:-1] + b',"image":"' + encoded + b'"}')]),
                                   'photo.stored carries the photo bytes')

    def test_events_that_fail_the_consumer_check(self):
        key, value = stored_record()
        self.assertProblem(event_problems(stored=[(key, value[:-1])]), 'S02-11 consumer check')
        rkey, rvalue = result_record()
        self.assertProblem(event_problems(results=[(rkey, b'{}')]), 'recognition.completed does not pass')

    def test_storage_must_hold_the_uploaded_bytes_privately(self):
        self.assertProblem(checkpoint.check_storage({'exists': False}, CONTENT), 'not in storage')
        for field, value, fragment in (('etag', '0' * 32, 'ETag'), ('reader_bytes', CONTENT[:-1], 'read back'),
                                       ('anonymous_status', 200, 'anonymous read returned 200'),
                                       ('anonymous_status', None, 'anonymous read returned None')):
            with self.subTest(field=field, value=value):
                self.assertProblem(checkpoint.check_storage({**GOOD_STORAGE, field: value}, CONTENT), fragment)
        self.assertEqual(checkpoint.check_storage({**GOOD_STORAGE, 'anonymous_status': 403}, CONTENT), [])

    def test_reference_store_holds_one_reference_and_no_bytes(self):
        self.assertProblem(reference_problems([]), '0 reference rows')
        self.assertProblem(reference_problems([row(), row()]), '2 reference rows')
        self.assertProblem(reference_problems(None), 'did not return a list')
        self.assertProblem(reference_problems([row(session_id='other')]), 'names another session')
        for field in ('container', 'object_id', 'etag'):
            with self.subTest(field=field):
                self.assertProblem(reference_problems([row(**{field: 'other'})]), f'{field} differs')
        for name, encoded in (('raw', CONTENT), ('hex', CONTENT.hex()),
                              ('base64', base64.b64encode(CONTENT).decode()),
                              ('urlsafe', base64.urlsafe_b64encode(CONTENT).decode())):
            with self.subTest(encoding=name):
                self.assertProblem(reference_problems([row(image=encoded)]), 'holds the photo bytes')
                self.assertProblem(reference_problems([row(), {'photo_id': 'x', 'blob': {'nested': [encoded]}}]),
                                   'holds the photo bytes')

    def test_offsets_must_be_committed_to_the_end(self):
        self.assertProblem(checkpoint.check_offsets({0: 0}, {0: 1}), 'committed 0')
        self.assertProblem(checkpoint.check_offsets({}, {2: 1}), 'committed None')
        self.assertEqual(checkpoint.check_offsets({}, {0: 0, 1: 0}), [])

    def test_upload_response_follows_the_contract(self):
        body = {'photo_id': PHOTO_ID, 'state': 'stored', 'session_id': BINDING['session_id'],
                'correlation_id': CORRELATION}

        def check(status, value):
            return checkpoint.check_upload_response(status, value, binding=BINDING, correlation_id=CORRELATION)
        self.assertEqual(check(201, body), (PHOTO_ID, []))
        for status, value, fragment in (
                (200, body, 'HTTP 200'), (503, None, 'HTTP 503'), (201, None, 'not the contract body'),
                (201, {**body, 'extra': 1}, 'not the contract body'),
                (201, {**body, 'state': 'failed'}, 'state'), (201, {**body, 'session_id': 'x'}, 'another session'),
                (201, {**body, 'correlation_id': 'x'}, 'lost the correlation ID'),
                (201, {**body, 'photo_id': 'bad id!'}, 'not a valid ID')):
            with self.subTest(status=status, value=value):
                photo_id, problems = check(status, value)
                self.assertIsNone(photo_id)
                self.assertProblem(problems, fragment)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.standins = json.loads((ROOT / 'tests/integration/checkpoint1.standins.json').read_text())

    def load(self, config):
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as handle:
            json.dump(config, handle)
        try:
            return checkpoint.load_config(handle.name)
        finally:
            Path(handle.name).unlink()

    def test_standin_configuration_loads_and_is_not_evidence(self):
        config = self.load(self.standins)
        self.assertIs(config['evidence'], False)
        self.assertTrue(all(s['standin'] for s in config['services']))
        self.assertIn('NOT S02-19 evidence', checkpoint.STANDIN_LABEL)

    def test_an_evidence_run_refuses_standins(self):
        config = deepcopy(self.standins)
        config['evidence'] = True
        with self.assertRaisesRegex(checkpoint.ConfigError, 'cannot use stand-ins'):
            self.load(config)
        for service in config['services']:
            service.pop('standin')
        with self.assertRaisesRegex(checkpoint.ConfigError, 'cannot use stand-ins'):
            self.load(config)   # still generated identities and the stand-in storage probe

    def test_configuration_must_be_complete(self):
        for change, fragment in (
                (lambda c: c.update(extra=1), 'unknown configuration keys'),
                (lambda c: c.update(evidence='no'), '"evidence" must be true or false'),
                (lambda c: c['services'].pop(2), 'no "worker" service'),
                (lambda c: c['services'][1].pop('base_url'), 'base_url'),
                (lambda c: c['storage'].update(kind='swift'), 'storage kind'),
                (lambda c: c['storage'].pop('container'), 'container'),
                (lambda c: c['storage'].pop('auth_url'), 'standin storage needs an auth_url'),
                (lambda c: c['services'].pop(0), 'standin storage needs an auth_url and an "objectstore"'),
                (lambda c: c.update(reference_probe='cat'), 'reference_probe'),
                (lambda c: c.update(identities='inline'), '"identities" must be')):
            config = deepcopy(self.standins)
            change(config)
            with self.subTest(fragment=fragment), self.assertRaisesRegex(checkpoint.ConfigError, fragment):
                self.load(config)

    def test_pinned_swift_configuration_loads_and_is_not_evidence(self):
        saio = json.loads((ROOT / 'tests/integration/checkpoint1.saio.json').read_text())
        config = self.load(saio)
        self.assertEqual(config['storage']['kind'], 'saio')
        self.assertNotIn('objectstore', [s['name'] for s in config['services']])
        saio['evidence'] = True
        with self.assertRaisesRegex(checkpoint.ConfigError, 'cannot use stand-ins'):
            self.load(saio)
        for service in saio['services']:
            service.pop('standin')
        saio['identities'] = 'external'
        with self.assertRaisesRegex(checkpoint.ConfigError, 'cannot use stand-ins'):
            self.load(saio)   # the throwaway Swift container is rehearsal storage only

    def test_each_service_gets_only_its_own_storage_identity(self):
        for change, fragment in (
                (lambda c: c['services'][2].update(swift_identity='uploader'),
                 'worker must get the reader storage identity, not uploader'),
                (lambda c: c['services'][1].pop('swift_identity'), 'uploader must get the uploader storage identity'),
                (lambda c: c['services'][2].update(swift_identity='cleanup'), 'swift_identity must be one of'),
                (lambda c: c['services'][0].pop('standin'), 'only the stand-in object store gets the user table')):
            config = deepcopy(self.standins)
            change(config)
            with self.subTest(fragment=fragment), self.assertRaisesRegex(checkpoint.ConfigError, fragment):
                self.load(config)

    def test_credential_files_are_per_identity_and_owner_only(self):
        ids = checkpoint.swift.make_identities(iter(['k1', 'k2', 'k3']).__next__, ACCOUNT)
        with tempfile.TemporaryDirectory() as folder:
            files = checkpoint.write_credentials(Path(folder), ids, 'https://127.0.0.1:1')
            self.assertEqual(stat.S_IMODE(os.stat(Path(folder) / 'credentials').st_mode), 0o700)
            for kind, path in files.items():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, kind)
            self.assertEqual(json.loads(files['reader'].read_text()),
                             {'auth_type': 'v1tempauth', 'auth_url': 'https://127.0.0.1:1',
                              'user': f'{ACCOUNT}:reader', 'key': 'k2'})
            self.assertNotIn('k1', files['reader'].read_text())
            self.assertEqual(json.loads(files['users'].read_text())[f'{ACCOUNT}:cleanup'], {'key': 'k3', 'admin': True})
            self.assertEqual(checkpoint.service_credential({'swift_identity': 'reader'}, files),
                             {'CIRRUS_SWIFT_CREDENTIAL_FILE': str(files['reader'])})
            self.assertEqual(checkpoint.service_credential({'swift_identity': 'users'}, files),
                             {'CIRRUS_STANDIN_SWIFT_USERS': str(files['users'])})
            self.assertEqual(checkpoint.service_credential({}, files), {})

    def test_a_keystone_credential_file_is_not_read_as_tempauth(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'reader.json'
            path.write_text(json.dumps({'auth_type': 'v3applicationcredential', 'auth_url': 'https://x/v3',
                                        'application_credential_id': 'a', 'application_credential_secret': 'b'}))
            with self.assertRaisesRegex(checkpoint.swift.SwiftError, 'phase C'):
                checkpoint.swift.SwiftClient.from_file(path)

    def test_placeholders_expand_everywhere(self):
        self.assertEqual(checkpoint.expand({'a': ['{python} x', {'b': '{port_uploader}'}], 'n': 1},
                                           {'python': 'py', 'port_uploader': '8080'}),
                         {'a': ['py x', {'b': '8080'}], 'n': 1})


class SwiftContainerTests(unittest.TestCase):
    BASE = ('[DEFAULT]\nbind_port = 8080\n\n[pipeline:main]\npipeline = tempauth proxy-server\n\n'
            '[filter:tempauth]\nuse = egg:swift#tempauth\nuser_admin_admin = admin .admin .reseller_admin\n'
            'user_test_tester = testing .admin\nuser_test_tester3 = testing3\n\n[filter:staticweb]\n')

    def test_only_the_runs_users_remain(self):
        ids = checkpoint.swift.make_identities(iter(['k1', 'k2', 'k3']).__next__, ACCOUNT)
        self.assertEqual([i['user'] for i in ids.values()],
                         [f'{ACCOUNT}:uploader', f'{ACCOUNT}:reader', f'{ACCOUNT}:cleanup'])
        config = checkpoint.swift.replace_users(self.BASE, ids)
        # Only cleanup is the account admin; uploader and reader get access through ACLs alone.
        self.assertIn(f'user_{ACCOUNT}_uploader = k1\nuser_{ACCOUNT}_reader = k2\n'
                      f'user_{ACCOUNT}_cleanup = k3 .admin\n', config)
        for default in ('user_admin_admin', 'user_test_tester', 'testing'):
            self.assertNotIn(default, config)
        self.assertIn('[filter:staticweb]', config)

    def test_the_account_is_a_32_hex_project_id(self):
        self.assertRegex(checkpoint.swift.new_account(), r'^[0-9a-f]{32}$')
        with self.assertRaisesRegex(ValueError, '32 lowercase hex'):
            checkpoint.swift.make_identities(lambda: 'k', 's0219')

    def test_the_proxy_serves_https_only(self):
        config = checkpoint.swift.enable_tls(self.BASE)
        self.assertTrue(config.startswith('[DEFAULT]\ncert_file = /etc/swift/tls/server.crt\n'
                                          'key_file = /etc/swift/tls/server.key\n'))
        with self.assertRaisesRegex(RuntimeError, 'no \\[DEFAULT\\] section'):
            checkpoint.swift.enable_tls('[pipeline:main]\n')

    def test_an_image_without_a_tempauth_block_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'no tempauth user block'):
            checkpoint.swift.replace_users('[pipeline:main]\n', checkpoint.swift.make_identities(lambda: 'k', ACCOUNT))

    def test_the_run_certificate_verifies_for_127_0_0_1_and_the_ca_key_is_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            ca, server = checkpoint.swift.make_tls(folder)
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ['ca.crt', 'server'])
            self.assertEqual(stat.S_IMODE((server / 'server.key').stat().st_mode), 0o600)
            verified = subprocess.run(['openssl', 'verify', '-CAfile', str(ca), '-verify_ip', '127.0.0.1',
                                       '-purpose', 'sslserver', str(server / 'server.crt')],
                                      capture_output=True, text=True)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            wrong = subprocess.run(['openssl', 'verify', '-CAfile', str(ca), '-verify_hostname', 'swift.example',
                                    str(server / 'server.crt')], capture_output=True, text=True)
            self.assertNotEqual(wrong.returncode, 0)
            context = checkpoint.swift.tls_context(str(ca))
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_the_image_is_pinned_by_digest(self):
        self.assertRegex(checkpoint.swift.image(), r'^openstackswift/saio:[\w.-]+@sha256:[0-9a-f]{64}$')


class PhotoTests(unittest.TestCase):
    def test_synthetic_photo_is_a_small_deterministic_png(self):
        self.assertTrue(CONTENT.startswith(b'\x89PNG\r\n\x1a\n'))
        self.assertEqual(CONTENT, checkpoint.synthetic_png('abc123'))
        self.assertNotEqual(CONTENT, checkpoint.synthetic_png('other'))
        self.assertLess(len(CONTENT), 4096)

    def test_binding_is_run_unique_and_valid(self):
        binding = checkpoint.make_binding('abc123')
        self.assertNotEqual(binding, checkpoint.make_binding('def456'))
        for field in ('session_id', 'snapshot_id', 'module_id'):
            self.assertTrue(events._valid_id(binding[field]), field)


if __name__ == '__main__':
    unittest.main()
