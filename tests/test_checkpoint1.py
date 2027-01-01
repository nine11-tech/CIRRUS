"""S02-19 checkpoint runner, offline: the evidence checks, the configuration rules and the
synthetic photo. The end-to-end run (`make checkpoint1`) needs Docker and a broker."""
import base64
from copy import deepcopy
from hashlib import md5
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import platform
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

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
            self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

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


AS_ROOT = platform.system() == 'Linux' and os.geteuid() == 0


def _ownership_enforced():
    """True if the temporary folder's file system keeps another UID out of a 0700 folder
    (some shared mounts, such as a desktop VM's host share, do not)."""
    if not AS_ROOT:
        return False
    with tempfile.TemporaryDirectory() as folder:
        os.chmod(folder, 0o711)
        owner, other = checkpoint.service_uids(['a', 'b']).values()
        private = Path(folder) / 'private'
        private.mkdir(mode=0o700)
        os.chown(private, owner, owner)
        result = subprocess.run([sys.executable, '-I', '-c', f'import os; os.listdir({str(private)!r})'],
                                user=other, group=other, extra_groups=[], capture_output=True)
        return result.returncode != 0


ISOLATED = _ownership_enforced()
ISOLATION_SKIP = 'needs root on Linux and a temporary folder that enforces file ownership'
SERVICES = [{'name': 'objectstore', 'swift_identity': 'users'}, {'name': 'uploader', 'swift_identity': 'uploader'},
            {'name': 'worker', 'swift_identity': 'reader'}]


def identities():
    return checkpoint.swift.make_identities(iter(['key-uploader-1', 'key-reader-22', 'key-cleanup-333']).__next__,
                                            ACCOUNT)


class IsolationTests(unittest.TestCase):
    """High 1: each service runs under its own UID and reads only its own credential."""

    def test_isolation_needs_root_on_linux(self):
        with mock.patch.object(checkpoint.os, 'geteuid', return_value=1000), \
                mock.patch.object(checkpoint.platform, 'system', return_value='Linux'):
            with self.assertRaisesRegex(checkpoint.ConfigError, 'needs root'):
                checkpoint.require_isolation()

    def test_service_uids_are_distinct_and_belong_to_no_account(self):
        uids = checkpoint.service_uids(['objectstore', 'uploader', 'worker'])
        self.assertEqual(len(set(uids.values())), 3)
        self.assertTrue(all(uid >= checkpoint.UID_BASE for uid in uids.values()))
        with mock.patch.object(checkpoint.pwd, 'getpwuid', return_value=object()):
            with self.assertRaisesRegex(checkpoint.ConfigError, 'an existing account'):
                checkpoint.service_uids(['uploader'])

    def test_a_uid_whose_gid_is_a_group_or_that_runs_processes_is_refused(self):
        with mock.patch.object(checkpoint.grp, 'getgrgid', return_value=object()):
            with self.assertRaisesRegex(checkpoint.ConfigError, 'an existing group'):
                checkpoint.service_uids(['uploader'])
        with mock.patch.object(checkpoint, 'uid_processes', return_value=[4242]):
            with self.assertRaisesRegex(checkpoint.ConfigError, 'processes already run as UID'):
                checkpoint.service_uids(['uploader'])

    def run_until_isolation(self, first_check):
        """run() with everything before the first isolation check stubbed; returns the record and
        whether any service was started."""
        import broker_check
        config = checkpoint.load_config(ROOT / 'tests/integration/checkpoint1.standins.json')
        prepared = {name: {'uid': 1, 'home': Path('/nonexistent'), 'env': {}}
                    for name in ('objectstore', 'uploader', 'worker', checkpoint.REFERENCE_PROBE)}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(checkpoint, 'require_isolation'), \
                mock.patch.object(broker_check, 'start_broker', return_value=(None, '127.0.0.1:1')), \
                mock.patch.object(broker_check, 'free_port', return_value=1), \
                mock.patch.object(checkpoint, 'remove_container'), \
                mock.patch.object(checkpoint, 'docker_absent', return_value=True), \
                mock.patch.object(checkpoint, 'service_uids',
                                  return_value={n: 2_000_000_100 + i for i, n in enumerate(prepared)}), \
                mock.patch.object(checkpoint, 'kill_uid', return_value=True), \
                mock.patch.object(checkpoint, 'uid_processes', return_value=[]), \
                mock.patch.object(checkpoint, 'scratch_leftovers', return_value=[]), \
                mock.patch.object(checkpoint, 'prepare_services', return_value=prepared), \
                mock.patch.object(checkpoint, 'reference_store', return_value=Path('/nonexistent/store')), \
                mock.patch.object(checkpoint, 'check_isolation', return_value=first_check), \
                mock.patch.object(broker_check, 'wait_for_broker', side_effect=RuntimeError('stop here')), \
                mock.patch.object(checkpoint, 'start_service') as start:
            record = checkpoint.run(config, kafka=None, record_path=Path(folder) / 'r.json', log=lambda _: None)
        return record, start.called

    def test_isolation_is_checked_before_any_service_starts(self):
        record, started = self.run_until_isolation(['worker can read services/uploader/credential.json'])
        self.assertFalse(started)
        self.assertIn('worker can read services/uploader/credential.json', record['problems'])
        self.assertIn('run stopped: RuntimeError: service isolation failed before start', record['problems'])
        record, _ = self.run_until_isolation([])
        self.assertIn('run stopped: RuntimeError: stop here', record['problems'])

    @unittest.skipUnless(ISOLATED, ISOLATION_SKIP)
    def test_no_service_uid_reaches_the_docker_socket(self):
        import socket
        with tempfile.TemporaryDirectory() as folder:
            run_dir = Path(folder)
            os.chmod(run_dir, 0o711)
            uids = checkpoint.service_uids([s['name'] for s in SERVICES])
            prepared = checkpoint.prepare_services(run_dir, SERVICES, uids, identities(), 'https://127.0.0.1:1', None)
            path = str(run_dir / 'docker.sock')
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(path)
                server.listen()
                with mock.patch.object(checkpoint, 'PRIVILEGED_SOCKETS', (path,)):
                    os.chmod(path, 0o600)
                    self.assertEqual(checkpoint.check_isolation(prepared, {}, run_dir), [])
                    os.chmod(path, 0o666)
                    self.assertIn('worker can read docker.sock', checkpoint.check_isolation(prepared, {}, run_dir))

    @unittest.skipUnless(AS_ROOT, 'needs root on Linux')
    def test_a_service_has_a_process_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            os.chmod(folder, 0o711)
            uid = checkpoint.service_uids(['limited'])['limited']
            service = {'name': 'limited', 'command': [sys.executable, '-I', '-c',
                                                      'import resource; print(*resource.getrlimit(resource.RLIMIT_NPROC))']}
            process = checkpoint.start_service(service, {}, Path(folder), uid, checkpoint.swift.Redactor())
            process.wait(30)
            checkpoint.stop_service(process, uid)
            self.assertEqual((Path(folder) / 'limited.log').read_text().split(), [str(checkpoint.SERVICE_NPROC)] * 2)

    @unittest.skipUnless(ISOLATED, ISOLATION_SKIP)
    def test_each_service_folder_holds_only_its_own_credential(self):
        ids = identities()
        with tempfile.TemporaryDirectory() as folder:
            run_dir = Path(folder)
            os.chmod(run_dir, 0o711)   # as run() leaves it
            uids = checkpoint.service_uids([s['name'] for s in SERVICES])
            prepared = checkpoint.prepare_services(run_dir, SERVICES, uids, ids, 'https://127.0.0.1:1', None)
            for name, info in prepared.items():
                home = info['home'].stat()
                self.assertEqual((home.st_uid, stat.S_IMODE(home.st_mode)), (uids[name], 0o700), name)
                for path in info['home'].iterdir():
                    self.assertEqual((path.stat().st_uid, stat.S_IMODE(path.stat().st_mode)), (uids[name], 0o400))
            reader = Path(prepared['worker']['env']['CIRRUS_SWIFT_CREDENTIAL_FILE'])
            self.assertEqual(json.loads(reader.read_text()), {'auth_type': 'v1tempauth', 'auth_url': 'https://127.0.0.1:1',
                                                              'user': f'{ACCOUNT}:reader', 'key': 'key-reader-22'})
            everything = b''.join(p.read_bytes() for p in run_dir.rglob('*') if p.is_file()
                                  and 'objectstore' not in p.parts)
            self.assertNotIn(b'key-cleanup-333', everything)   # only the object store's user table has it
            self.assertEqual(checkpoint.check_isolation(prepared, {}, run_dir), [])

    @unittest.skipUnless(ISOLATED, ISOLATION_SKIP)
    def test_a_readable_credential_or_runner_file_fails_the_check(self):
        with tempfile.TemporaryDirectory() as folder:
            run_dir = Path(folder)
            os.chmod(run_dir, 0o711)
            uids = checkpoint.service_uids([s['name'] for s in SERVICES])
            prepared = checkpoint.prepare_services(run_dir, SERVICES, uids, identities(), 'https://127.0.0.1:1', None)
            os.chmod(prepared['uploader']['home'], 0o755)
            os.chmod(prepared['uploader']['home'] / 'credential.json', 0o444)
            (run_dir / 'proxy-server.conf').write_text('user_x = key\n')
            os.chmod(run_dir / 'proxy-server.conf', 0o644)
            problems = checkpoint.check_isolation(prepared, {}, run_dir)
            self.assertIn('worker can read services/uploader/credential.json', problems)
            self.assertIn('worker can read proxy-server.conf', problems)

    @unittest.skipUnless(ISOLATED, ISOLATION_SKIP)
    def test_a_service_runs_under_its_uid_with_no_other_groups(self):
        with tempfile.TemporaryDirectory() as folder:
            run_dir = Path(folder)
            uid = checkpoint.service_uids(['probe'])['probe']
            service = {'name': 'probe', 'command': [sys.executable, '-c',
                                                    'import os; print(os.getuid(), os.getgid(), os.getgroups())']}
            process = checkpoint.start_service(service, {}, run_dir, uid, checkpoint.swift.Redactor())
            process.wait(30)
            checkpoint.stop_service(process, uid)
            self.assertEqual((run_dir / 'probe.log').read_text().split(), [str(uid), str(uid), '[]'])
            self.assertEqual(stat.S_IMODE((run_dir / 'probe.log').stat().st_mode), 0o600)


class _Server:
    """A loopback HTTP server answering with `respond(handler)`; records what reached it."""

    def __init__(self, respond):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def handle_one(self):
                outer.requests.append((self.command, self.path, dict(self.headers)))
                status, headers = respond(self)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header('Content-Length', '0')
                self.end_headers()
            do_GET = do_HEAD = do_PUT = do_POST = do_DELETE = handle_one

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RedirectTests(unittest.TestCase):
    """High 2: no redirect is followed, and a token goes only to the authenticated endpoint."""

    def setUp(self):
        self.elsewhere = _Server(lambda h: (200, {}))
        self.addCleanup(self.elsewhere.close)

    def serve(self, respond):
        server = _Server(respond)
        self.addCleanup(server.close)
        return server

    def client(self, server):
        return checkpoint.swift.SwiftClient(server.url, {'user': f'{ACCOUNT}:reader', 'key': 'key-reader-22'})

    def assertNothingReachedElsewhere(self):
        self.assertEqual(self.elsewhere.requests, [])

    def test_an_authentication_redirect_is_refused(self):
        server = self.serve(lambda h: (302, {'Location': f'{self.elsewhere.url}/auth/v1.0'}))
        with self.assertRaisesRegex(checkpoint.swift.SwiftError, 'redirected .*HTTP 302'):
            self.client(server).authenticate()
        self.assertNothingReachedElsewhere()

    def test_a_storage_redirect_is_refused_and_the_token_is_not_resent(self):
        def respond(handler):
            if handler.path == '/auth/v1.0':
                port = handler.server.server_address[1]
                return 200, {'X-Auth-Token': 'AUTH_tk' + 'a' * 32,
                             'X-Storage-Url': f'http://127.0.0.1:{port}/v1/AUTH_{ACCOUNT}'}
            return 307, {'Location': f'{self.elsewhere.url}/v1/AUTH_{ACCOUNT}/c/o'}
        server = self.serve(respond)
        with self.assertRaisesRegex(checkpoint.swift.SwiftError, 'redirected the request .*HTTP 307'):
            self.client(server).request('GET', 'c', 'o')
        self.assertNothingReachedElsewhere()
        self.assertEqual([path for _, path, _ in server.requests], ['/auth/v1.0', f'/v1/AUTH_{ACCOUNT}/c/o'])

    def test_a_storage_url_off_the_authenticated_endpoint_gets_no_token(self):
        for storage_url in (f'{self.elsewhere.url}/v1/AUTH_{ACCOUNT}',              # another port
                            f'http://localhost:{{port}}/v1/AUTH_{ACCOUNT}',          # another host name
                            'https://127.0.0.1:{port}/v1/AUTH_' + ACCOUNT,           # another scheme
                            'http://127.0.0.1:{port}/auth/AUTH_' + ACCOUNT,          # not under /v1/
                            'http://' + 'user:pw@127.0.0.1:{port}/v1/AUTH_' + ACCOUNT):   # userinfo
            with self.subTest(storage_url=storage_url):
                def respond(handler, storage_url=storage_url):
                    port = handler.server.server_address[1]
                    return 200, {'X-Auth-Token': 'AUTH_tk' + 'b' * 32, 'X-Storage-Url': storage_url.format(port=port)}
                server = self.serve(respond)
                client = self.client(server)
                with self.assertRaises(checkpoint.swift.SwiftError):
                    client.request('GET', 'c', 'o')
                self.assertIsNone(client.token)
                self.assertEqual([path for _, path, _ in server.requests], ['/auth/v1.0'])
        self.assertNothingReachedElsewhere()

    def test_plain_http_is_refused_off_loopback(self):
        for url in ('http://swift.example:8080', 'http://10.0.0.5:8080', 'ftp://127.0.0.1', 'https://' + 'u:p@swift.example'):
            with self.subTest(url=url), self.assertRaises(checkpoint.swift.SwiftError):
                checkpoint.swift.SwiftClient(url, {'user': 'a:b', 'key': 'k'})
        checkpoint.swift.SwiftClient('https://swift.example:8080', {'user': 'a:b', 'key': 'k'})

    def test_names_cannot_change_the_request_path(self):
        client = checkpoint.swift.SwiftClient('http://127.0.0.1:1', {'user': 'a:b', 'key': 'k'})
        for container, object_id in (('c', '../other'), ('c/d', 'o'), ('c', 'o?x=1'), ('', 'o')):
            with self.subTest(container=container, object_id=object_id), \
                    self.assertRaisesRegex(checkpoint.swift.SwiftError, 'allowed characters'):
                client.request('GET', container, object_id)

    def test_the_upload_bearer_is_not_sent_on_after_a_redirect(self):
        server = self.serve(lambda h: (307, {'Location': f'{self.elsewhere.url}/sessions/x/photos'}))
        status, body = checkpoint.post_photo(server.url, BINDING, CONTENT, bearer='bearer-value-1234',
                                             correlation_id=CORRELATION, idempotency_key='k')
        self.assertEqual((status, body), (307, None))
        self.assertNothingReachedElsewhere()


class CleanupTests(unittest.TestCase):
    """Medium 3: every registered step runs and is verified on its own."""

    def test_every_step_runs_and_failures_are_named(self):
        ran = []
        results = {}
        cleanup = checkpoint.Cleanup(results, checkpoint.swift.Redactor())

        def boom():
            ran.append('raises')
            raise RuntimeError('docker rm failed')
        cleanup.add('first', lambda: ran.append('first'))
        cleanup.add('raises', boom)
        cleanup.add('left_behind', lambda: ran.append('left_behind'), lambda: False)
        cleanup.add('skipped', lambda: 'not needed')
        cleanup.add('false', lambda: False)
        problems = cleanup.run()
        self.assertEqual(ran, ['left_behind', 'raises', 'first'])
        self.assertEqual(results, {'skipped': 'not needed', 'false': 'FAILED: still present',
                                   'left_behind': 'FAILED: still present',
                                   'raises': 'FAILED: RuntimeError: docker rm failed', 'first': 'ok'})
        self.assertEqual(len(problems), 3)

    def test_docker_that_cannot_answer_is_not_reported_as_removed(self):
        failed = subprocess.CompletedProcess([], 1, '', 'Cannot connect to the Docker daemon')
        with mock.patch.object(checkpoint.subprocess, 'run', return_value=failed):
            with self.assertRaisesRegex(RuntimeError, 'docker ps failed'):
                checkpoint.docker_absent('cirrus-kafka-check-x')
            with self.assertRaisesRegex(RuntimeError, 'docker rm failed'):
                checkpoint.remove_container('cirrus-kafka-check-x')
        gone = subprocess.CompletedProcess([], 1, '', 'Error response from daemon: No such container: x')
        with mock.patch.object(checkpoint.subprocess, 'run', return_value=gone):
            checkpoint.remove_container('cirrus-kafka-check-x')
        listed = subprocess.CompletedProcess([], 0, 'cirrus-kafka-check-x\n', '')
        with mock.patch.object(checkpoint.subprocess, 'run', return_value=listed):
            self.assertFalse(checkpoint.docker_absent('cirrus-kafka-check-x'))

    @unittest.skipUnless(AS_ROOT, 'needs root on Linux')
    def test_stopping_a_service_kills_everything_under_its_uid(self):
        """Children that ignore SIGTERM, including one that left the session and process group
        (setsid), do not outlive the service."""
        escape = ('import os, signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
                  'if os.fork() == 0:\n    os.setsid()\n    os.fork() or time.sleep(120)\n    time.sleep(120)\n'
                  'time.sleep(120)\n')
        with tempfile.TemporaryDirectory() as folder:
            os.chmod(folder, 0o711)
            uid = checkpoint.service_uids(['escape'])['escape']
            service = {'name': 'escape', 'command': [sys.executable, '-I', '-c', escape]}
            process = checkpoint.start_service(service, {}, Path(folder), uid, checkpoint.swift.Redactor())
            deadline = time.monotonic() + 10
            while len(checkpoint.uid_processes(uid)) < 3 and time.monotonic() < deadline:
                time.sleep(0.1)
            sessions = {os.getsid(pid) for pid in checkpoint.uid_processes(uid)}
            self.assertGreater(len(sessions), 1, 'a child should have left the service session')
            with mock.patch.object(checkpoint, 'STOP_SECONDS', 3):
                self.assertTrue(checkpoint.stop_service(process, uid))
            self.assertEqual(checkpoint.uid_processes(uid), [])
            self.assertTrue(process.log_file.closed)

    def test_processes_are_found_by_uid(self):
        self.assertIn(os.getpid(), checkpoint.uid_processes(os.getuid()))
        self.assertEqual(checkpoint.uid_processes(checkpoint.UID_BASE - 1), [])

    def test_a_uid_whose_processes_survive_is_not_reported_gone(self):
        with mock.patch.object(checkpoint, 'uid_processes', return_value=[4242]), \
                mock.patch.object(checkpoint.subprocess, 'run') as killer, \
                mock.patch.object(checkpoint, 'STOP_SECONDS', 0.3):
            self.assertFalse(checkpoint.kill_uid(2_000_000_123))
        self.assertTrue(killer.called)
        self.assertEqual((killer.call_args.kwargs['user'], killer.call_args.kwargs['extra_groups']),
                         (2_000_000_123, []))
        self.assertIn('os.kill(-1, signal.SIGKILL)', killer.call_args.args[0][-1])

    def run_with_failing_start(self, *, absent):
        """run() where the broker fails after its container may exist."""
        import broker_check
        removed = []
        config = checkpoint.load_config(ROOT / 'tests/integration/checkpoint1.standins.json')
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(checkpoint, 'require_isolation'), \
                mock.patch.object(broker_check, 'start_broker', side_effect=RuntimeError('broker failed to start')), \
                mock.patch.object(checkpoint, 'remove_container', side_effect=removed.append), \
                mock.patch.object(checkpoint, 'docker_absent', return_value=absent):
            record = checkpoint.run(config, kafka=None, record_path=Path(folder) / 'record.json', log=lambda _: None)
            written = json.loads((Path(folder) / 'record.json').read_text())
        return record, written, removed

    def test_a_broker_that_fails_to_start_is_still_removed(self):
        record, written, removed = self.run_with_failing_start(absent=True)
        self.assertEqual(len(removed), 1)
        self.assertTrue(removed[0].startswith('cirrus-kafka-check-'))
        self.assertEqual(written['cleanup'], {'broker': 'ok', 'run_dir': 'ok'})
        self.assertEqual(written['status'], 'FAIL')
        self.assertIn('run stopped: RuntimeError: broker failed to start', written['problems'])

    def test_a_container_left_behind_fails_the_run(self):
        record, written, _ = self.run_with_failing_start(absent=False)
        self.assertEqual(written['cleanup']['broker'], 'FAILED: still present')
        self.assertIn('cleanup broker FAILED: still present', written['problems'])


class LeakageTests(unittest.TestCase):
    """Medium 4: no run secret in problems, the record, log tails or command lines."""
    RUN_KEY = 'key-reader-22-abcdefgh'

    def redactor(self):
        redact = checkpoint.swift.Redactor()
        redact.add(self.RUN_KEY)
        return redact

    def assertClean(self, text):
        for form in (self.RUN_KEY, base64.b64encode(self.RUN_KEY.encode()).decode(), self.RUN_KEY.encode().hex()):
            self.assertNotIn(form, text)

    def test_known_secrets_and_token_shapes_are_redacted_in_every_encoding(self):
        redact = self.redactor()
        text = (f'raw {self.RUN_KEY} json {json.dumps({"key": self.RUN_KEY})} '
                f'b64 {base64.b64encode(self.RUN_KEY.encode()).decode()} hex {self.RUN_KEY.encode().hex()} '
                f'X-Auth-Token: AUTH_tk{"c" * 32} standin-{"d" * 32} Authorization: Bearer other-bearer '
                f'"X-Auth-Key": "unseen-key"')
        cleaned = redact(text)
        self.assertClean(cleaned)
        for leftover in ('AUTH_tk', 'standin-d', 'other-bearer', 'unseen-key'):
            self.assertNotIn(leftover, cleaned)
        self.assertTrue(redact.leaks(text))
        self.assertFalse(redact.leaks(cleaned))

    def test_a_failed_command_is_described_without_its_arguments(self):
        error = subprocess.CalledProcessError(1, ['docker', 'run', '-e', f'KEY={self.RUN_KEY}', 'image'],
                                              output=self.RUN_KEY, stderr=self.RUN_KEY)
        text = checkpoint.describe(error, self.redactor())
        self.assertEqual(text, 'docker exited with status 1')
        self.assertClean(checkpoint.describe(ValueError(f'bad key {self.RUN_KEY}'), self.redactor()))

    def test_a_secret_never_goes_on_a_command_line(self):
        with self.assertRaisesRegex(checkpoint.ConfigError, 'command line would carry a run secret'):
            checkpoint.guard_argv(['python3', '-c', f'print("{self.RUN_KEY}")'], self.redactor())
        self.assertEqual(checkpoint.guard_argv(['python3', '-V'], self.redactor()), ['python3', '-V'])

    def test_a_service_log_that_printed_its_credential_is_redacted(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / 'worker.log'
            log.write_text('Traceback ...\n' + json.dumps({'user': 'a:reader', 'key': self.RUN_KEY}) +
                           f'\nX-Auth-Token: AUTH_tk{"e" * 32}\n')
            tail = checkpoint.log_tail(log, self.redactor())
            self.assertClean(tail)
            self.assertNotIn('AUTH_tke', tail)

    def test_the_record_never_carries_a_secret(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'record.json'
            record = {'problems': [f'run stopped: {self.RUN_KEY}'], 'commands': {'x': ['--key', self.RUN_KEY]}}
            checkpoint.finish(record, path, self.redactor())
            text = path.read_text()
            self.assertClean(text)
            self.assertEqual(json.loads(text)['status'], 'FAIL')
            self.assertIn('the record held a run secret; it was redacted', text)

    def test_the_client_registers_its_key_and_tokens(self):
        issued = 'AUTH_tk' + 'f' * 32

        def respond(handler):
            if handler.path == '/auth/v1.0':
                if handler.headers.get('X-Auth-Key') != self.RUN_KEY:
                    return 401, {}
                port = handler.server.server_address[1]
                return 200, {'X-Auth-Token': issued, 'X-Storage-Url': f'http://127.0.0.1:{port}/v1/AUTH_{ACCOUNT}'}
            return 204, {}
        server = _Server(respond)
        self.addCleanup(server.close)
        redact = checkpoint.swift.Redactor()
        client = checkpoint.swift.SwiftClient(server.url, {'user': 'a:reader', 'key': self.RUN_KEY}, redactor=redact)
        self.assertEqual(client.request('DELETE', 'c', 'o')[0], 204)
        self.assertTrue(redact.leaks(issued) and redact.leaks(self.RUN_KEY))
        wrong = checkpoint.swift.SwiftClient(server.url, {'user': 'a:reader', 'key': 'wrong-key-12345'})
        with self.assertRaises(checkpoint.swift.SwiftError) as caught:
            wrong.authenticate()
        self.assertNotIn('wrong-key-12345', str(caught.exception))

    def test_every_field_of_the_record_is_redacted(self):
        shape = 'AUTH_tk' + '9' * 32
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'record.json'
            record = {'problems': [], 'run_id': 'r1',
                      'checks': {'upload': [f'upload said {self.RUN_KEY}'], 'storage': [f'X-Auth-Token: {shape}']},
                      'cleanup': {'stop_worker': f'FAILED: {base64.b64encode(self.RUN_KEY.encode()).decode()}'},
                      'storage': {self.RUN_KEY: 'a key used as a key'}, 'commands': {'x': ['--key', self.RUN_KEY]}}
            returned = checkpoint.finish(record, path, self.redactor())
            text = path.read_text()
            self.assertClean(text)
            self.assertNotIn(shape, text)
            self.assertClean(json.dumps(returned))
            self.assertEqual(json.loads(text)['status'], 'FAIL')
            self.assertEqual(json.loads(text)['checks']['upload'], ['upload said [REDACTED]'])
            self.assertEqual(json.loads(text)['problems'], ['the record held a run secret; it was redacted'])

    def test_a_record_that_cannot_be_cleaned_keeps_no_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(checkpoint, 'scrub', lambda value, redact: value):
            path = Path(folder) / 'record.json'
            checkpoint.finish({'problems': [], 'run_id': 'r2', 'checks': {'x': self.RUN_KEY}}, path, self.redactor())
            written = json.loads(path.read_text())
        self.assertClean(json.dumps(written))
        self.assertEqual(set(written), {'issue', 'run_id', 'status', 'finished_at', 'problems'})
        self.assertEqual(written['status'], 'FAIL')

    def test_a_clean_record_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'record.json'
            checkpoint.finish({'problems': [], 'checks': {'kafka': 'ok'}}, path, self.redactor())
            self.assertEqual(json.loads(path.read_text())['status'], 'PASS')

    def test_a_token_the_runner_never_saw_still_fails_the_record(self):
        """A service's own session token (not a run key) in a check result."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'record.json'
            checkpoint.finish({'problems': [], 'checks': {'storage': ['AUTH_tk' + '7' * 32]}}, path, self.redactor())
            written = json.loads(path.read_text())
        self.assertEqual(written['status'], 'FAIL')
        self.assertEqual(written['checks']['storage'], ['[REDACTED]'])
        self.assertIn('the record held a run secret; it was redacted', written['problems'])

    def test_the_record_is_owner_only_and_never_written_through_a_link(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'elsewhere.txt'
            target.write_text('untouched')
            path = Path(folder) / 'records' / 'record.json'
            path.parent.mkdir()
            path.symlink_to(target)
            checkpoint.finish({'problems': []}, path, self.redactor())
            self.assertEqual(target.read_text(), 'untouched')
            self.assertFalse(path.is_symlink())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual([p.name for p in path.parent.iterdir()], ['record.json'])

    @unittest.skipUnless(AS_ROOT, 'needs root on Linux')
    def test_the_record_and_its_new_folders_go_to_the_checkouts_owner(self):
        owner = (4_000_001, 4_000_002)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a' / 'b' / 'record.json'
            checkpoint.finish({'problems': []}, path, self.redactor(), owner=owner)
            for created in (path, path.parent, path.parent.parent):
                self.assertEqual((created.stat().st_uid, created.stat().st_gid), owner, created)
            self.assertNotEqual(Path(folder).stat().st_uid, owner[0])


class RootBoundaryTests(unittest.TestCase):
    """As root, the runner runs only trusted code, and nothing it does not need runs as root."""

    def folder(self):
        # /tmp: a local, sticky folder (a desktop VM's host share may not keep modes).
        return tempfile.TemporaryDirectory(dir='/tmp' if os.path.isdir('/tmp') else None)

    def test_untrusted_paths_are_named(self):
        with self.folder() as folder:
            program = Path(folder) / 'docker'
            program.write_text('#!/bin/sh\n')
            os.chmod(program, 0o755)
            owners = {p.stat().st_uid for p in (program, *program.parents)}
            self.assertIsNone(checkpoint.untrusted(program, owners))
            os.chmod(program, 0o775)
            self.assertRegex(checkpoint.untrusted(program, owners), 'docker is writable by group or others')
            os.chmod(program, 0o755)
            os.chmod(folder, 0o777)
            self.assertRegex(checkpoint.untrusted(program, owners), 'writable by group or others')
            os.chmod(folder, 0o1777)   # sticky, like /tmp: others cannot replace the program
            self.assertIsNone(checkpoint.untrusted(program, owners))
            os.chmod(folder, 0o700)
            self.assertRegex(checkpoint.untrusted(program, owners - {program.stat().st_uid}), 'belongs to UID')
            link = Path(folder) / 'link'
            link.symlink_to(program)
            self.assertIsNone(checkpoint.untrusted(link, owners))
            os.chmod(program, 0o757)
            self.assertRegex(checkpoint.untrusted(link, owners), 'writable')   # the target is checked too

    def test_root_resets_path_and_refuses_an_untrusted_program(self):
        with self.folder() as folder, mock.patch.dict(os.environ, {'PATH': f'{folder}:/usr/bin'}):
            fake = Path(folder) / 'docker'
            fake.write_text('#!/bin/sh\n')
            os.chmod(fake, 0o777)
            real_which = checkpoint.shutil.which
            with mock.patch.object(checkpoint.shutil, 'which',
                                   side_effect=lambda name, path=None: str(fake) if name == 'docker'
                                   else real_which(name, path=path)) as which:
                with self.assertRaisesRegex(checkpoint.ConfigError, 'root would run untrusted code: .*docker: '):
                    checkpoint.harden_root()
            self.assertEqual(os.environ['PATH'], checkpoint.SAFE_PATH)
            self.assertTrue(all(call.kwargs['path'] == checkpoint.SAFE_PATH for call in which.call_args_list))

    def test_root_refuses_a_module_someone_else_can_change(self):
        with self.folder() as folder, mock.patch.dict(os.environ):
            module = Path(folder) / 'planted.py'
            module.write_text('')
            os.chmod(module, 0o666)
            planted = type(sys)('planted')
            planted.__file__ = str(module)
            with mock.patch.dict(sys.modules, {'planted': planted}), \
                    mock.patch.object(checkpoint, 'untrusted',
                                      side_effect=lambda path, owners: 'writable' if str(path) == str(module) else None):
                with self.assertRaisesRegex(checkpoint.ConfigError, 'planted.py: writable'):
                    checkpoint.harden_root()
                checked = {str(call.args[0]) for call in checkpoint.untrusted.call_args_list}
            self.assertIn(sys.executable, checked)
            self.assertIn(checkpoint.swift.__file__, checked)

    def test_isolation_hardens_root_before_anything_runs(self):
        with mock.patch.object(checkpoint.os, 'geteuid', return_value=0), \
                mock.patch.object(checkpoint.platform, 'system', return_value='Linux'), \
                mock.patch.object(checkpoint, 'harden_root', side_effect=checkpoint.ConfigError('untrusted')):
            with self.assertRaisesRegex(checkpoint.ConfigError, 'untrusted'):
                checkpoint.require_isolation()
        config = checkpoint.load_config(ROOT / 'tests/integration/checkpoint1.standins.json')
        with mock.patch.object(checkpoint, 'require_isolation', side_effect=checkpoint.ConfigError('no root')), \
                mock.patch.object(checkpoint, 'commit_state') as git:
            with self.assertRaisesRegex(checkpoint.ConfigError, 'no root'):
                checkpoint.run(config, kafka=None, record_path=Path('/nonexistent/record.json'))
        git.assert_not_called()

    def test_git_runs_as_the_checkouts_owner(self):
        done = subprocess.CompletedProcess([], 0, 'abc\n', '')
        with mock.patch.object(checkpoint.os, 'geteuid', return_value=0), \
                mock.patch.object(checkpoint, 'repository_owner', return_value=(1234, 1235)), \
                mock.patch.object(checkpoint.pwd, 'getpwuid', side_effect=KeyError), \
                mock.patch.object(checkpoint.subprocess, 'run', return_value=done) as git:
            checkpoint.commit_state()
        for call in git.call_args_list:
            self.assertEqual((call.kwargs['user'], call.kwargs['group'], call.kwargs['extra_groups']),
                             (1234, 1235, []))
            self.assertEqual(call.kwargs['env']['HOME'], '/nonexistent')
        with mock.patch.object(checkpoint.os, 'geteuid', return_value=0), \
                mock.patch.object(checkpoint, 'repository_owner', return_value=(0, 0)):
            self.assertEqual(checkpoint.as_owner(), {})

    def test_reference_commands_run_under_their_own_uid(self):
        done = subprocess.CompletedProcess([], 0, '[]', '')
        with mock.patch.object(checkpoint.subprocess, 'run', return_value=done) as call:
            checkpoint.run_reference(['probe', 's1'], {'PATH': '/usr/bin'}, 2_000_000_009, LeakageTests().redactor())
        kwargs = call.call_args.kwargs
        self.assertEqual((kwargs['user'], kwargs['group'], kwargs['extra_groups'], kwargs['umask']),
                         (2_000_000_009, 2_000_000_009, [], 0o077))
        with self.assertRaisesRegex(checkpoint.ConfigError, 'run secret'):
            checkpoint.run_reference(['probe', LeakageTests.RUN_KEY], {}, 2_000_000_009, LeakageTests().redactor())

    def test_reserved_or_unsafe_service_names_are_refused(self):
        base = json.loads((ROOT / 'tests/integration/checkpoint1.standins.json').read_text())
        for name in ('reference_probe', 'reference-store', '../uploader', 'a/b', 'worker'):
            config = deepcopy(base)
            config['services'].append({'name': name, 'command': ['true']})
            with self.subTest(name=name), tempfile.NamedTemporaryFile('w', suffix='.json') as handle:
                json.dump(config, handle)
                handle.flush()
                with self.assertRaisesRegex(checkpoint.ConfigError, 'reserved|distinct plain names'):
                    checkpoint.load_config(handle.name)

    @unittest.skipUnless(ISOLATED, ISOLATION_SKIP)
    def test_only_the_reference_probe_reads_the_reference_store(self):
        services = SERVICES + [{'name': checkpoint.REFERENCE_PROBE}]
        with tempfile.TemporaryDirectory() as folder:
            run_dir = Path(folder)
            os.chmod(run_dir, 0o711)
            uids = checkpoint.service_uids([s['name'] for s in services])
            prepared = checkpoint.prepare_services(run_dir, services, uids, identities(), 'https://127.0.0.1:1', None)
            store = checkpoint.reference_store(run_dir, uids['uploader'], uids[checkpoint.REFERENCE_PROBE])
            rows = store / 'references.jsonl'
            write = ('import os, sys\nfd = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW,'
                     ' 0o640)\nos.fchmod(fd, 0o640)\nos.write(fd, b"[]\\n")\n')   # as the stand-in uploader does
            subprocess.run([sys.executable, '-I', '-c', write, str(rows)], user=uids['uploader'], group=uids['uploader'],
                           extra_groups=[], umask=0o077, check=True)
            read = checkpoint.run_reference([sys.executable, '-I', '-c', 'import sys; print(open(sys.argv[1]).read())',
                                             str(rows)], {}, uids[checkpoint.REFERENCE_PROBE], checkpoint.swift.Redactor())
            self.assertEqual((read.returncode, read.stdout.strip()), (0, b'[]'))
            shared = {store: {'uploader', checkpoint.REFERENCE_PROBE}, rows: {'uploader', checkpoint.REFERENCE_PROBE}}
            self.assertEqual(checkpoint.check_isolation(prepared, {}, run_dir, shared=shared), [])
            probe_reads = [str(p) for p in prepared['uploader']['home'].iterdir()]
            seen = json.loads(subprocess.run([sys.executable, '-I', '-c', checkpoint.ISOLATION_PROBE, json.dumps(probe_reads)],
                                             user=uids[checkpoint.REFERENCE_PROBE], group=uids[checkpoint.REFERENCE_PROBE],
                                             extra_groups=[], capture_output=True, text=True, check=True).stdout)
            self.assertEqual(set(seen.values()), {'denied'})   # the probe never reads a credential
            os.chmod(store, 0o2755)
            os.chmod(rows, 0o644)
            problems = checkpoint.check_isolation(prepared, {}, run_dir, shared=shared)
            self.assertIn('worker can read services/reference-store/references.jsonl', problems)


launch_spec = importlib.util.spec_from_file_location('checkpoint1_launch', ROOT / 'tests/integration/checkpoint1_launch.py')
launcher = importlib.util.module_from_spec(launch_spec)
launch_spec.loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    """R1 P2-1/P2-2: nothing another account can change runs as root, checked before it runs."""

    def folder(self):
        return tempfile.TemporaryDirectory(dir='/tmp' if os.path.isdir('/tmp') else None)

    def accounts(self, path):
        return {Path(path).stat().st_uid} | {p.stat().st_uid for p in Path(path).parents}

    def test_a_module_someone_else_can_change_is_refused_before_it_runs(self):
        with self.folder() as folder:
            module = Path(folder) / 'planted_ok.py'
            module.write_text('RAN = True\n')
            os.chmod(module, 0o644)
            guard = launcher.CheckpointImportGuard(self.accounts(folder))
            self.assertIsNotNone(guard.find_spec('planted_ok', [folder]))
            os.chmod(module, 0o666)
            guard = launcher.CheckpointImportGuard(self.accounts(folder))
            with self.assertRaisesRegex(launcher.Untrusted, 'planted_ok.py is writable by group or others'):
                guard.find_spec('planted_ok', [folder])
            os.chmod(module, 0o644)
            os.chmod(folder, 0o777)
            guard = launcher.CheckpointImportGuard(self.accounts(folder))
            with self.assertRaisesRegex(launcher.Untrusted, 'writable by group or others'):
                guard.find_spec('planted_ok', [folder])
            guard = launcher.CheckpointImportGuard(self.accounts(folder) - {module.stat().st_uid})
            os.chmod(folder, 0o755)
            with self.assertRaisesRegex(launcher.Untrusted, 'belongs to UID'):
                guard.find_spec('planted_ok', [folder])

    def test_cached_bytecode_and_extension_libraries_are_checked(self):
        with self.folder() as folder:
            module = Path(folder) / 'cached_mod.py'
            module.write_text('')
            cache = Path(importlib.util.cache_from_source(str(module)))
            cache.parent.mkdir()
            cache.write_bytes(b'')
            os.chmod(cache, 0o666)
            with self.assertRaisesRegex(launcher.Untrusted, '.pyc is writable'):
                launcher.CheckpointImportGuard(self.accounts(folder)).find_spec('cached_mod', [folder])
            package = Path(folder) / 'extpkg'
            package.mkdir()
            (package / '__init__.py').write_text('')
            (package / f'_ext{importlib.machinery.EXTENSION_SUFFIXES[0]}').write_bytes(b'')
            libs = Path(folder) / 'extpkg.libs'
            libs.mkdir()
            (libs / 'librdkafka.so.1').write_bytes(b'')
            os.chmod(libs / 'librdkafka.so.1', 0o666)
            guard = launcher.CheckpointImportGuard(self.accounts(folder))
            with mock.patch.object(sys, 'path', [folder] + sys.path):
                with self.assertRaisesRegex(launcher.Untrusted, 'librdkafka.so.1 is writable'):
                    guard.find_spec('extpkg._ext', [str(package)])

    def test_the_launcher_needs_root_and_an_isolated_interpreter_without_site(self):
        with mock.patch.object(launcher.os, 'geteuid', return_value=1000):
            with self.assertRaisesRegex(SystemExit, 'needs root'):
                launcher.launch([])
        with mock.patch.object(launcher.os, 'geteuid', return_value=0), \
                mock.patch.object(sys, 'flags', mock.Mock(isolated=0, no_site=0)):
            with self.assertRaisesRegex(SystemExit, '-I -S'):
                launcher.launch([])

    def test_a_virtual_environment_is_found_under_dash_s_without_processing_pth_files(self):
        """-S leaves sys.prefix at the base interpreter: the venv is found from its pyvenv.cfg,
        only its own site-packages are added, its .pth never runs, and an untrusted pyvenv.cfg
        is refused."""
        with self.folder() as prefix:
            version = f'python{sys.version_info[0]}.{sys.version_info[1]}'
            (Path(prefix) / 'bin').mkdir()
            executable = Path(prefix) / 'bin' / 'python'
            executable.write_text('')
            config = Path(prefix) / 'pyvenv.cfg'
            config.write_text('home = /usr/bin\ninclude-system-site-packages = false\n')
            packages = Path(prefix) / 'lib' / version / 'site-packages'
            packages.mkdir(parents=True)
            marker = Path(prefix) / 'ran'
            (packages / 'evil.pth').write_text(f'import os; open({str(marker)!r}, "w").close()\n')
            with mock.patch.object(sys, 'executable', str(executable)):
                self.assertEqual(launcher.virtual_environment()[:2], (prefix, False))
                self.assertEqual(launcher.site_folders(launcher.CheckpointImportGuard(self.accounts(prefix))),
                                 [str(packages)])
                os.chmod(config, 0o666)
                with self.assertRaisesRegex(launcher.Untrusted, 'pyvenv.cfg is writable'):
                    launcher.site_folders(launcher.CheckpointImportGuard(self.accounts(prefix)))
                config.write_text('home = /usr/bin\ninclude-system-site-packages = true\n')
                self.assertEqual(launcher.virtual_environment()[1], True)
            self.assertFalse(marker.exists())
        with mock.patch.object(sys, 'executable', '/nonexistent/bin/python'):
            self.assertIsNone(launcher.virtual_environment())

    def test_the_checkout_must_belong_to_root_or_the_sudo_account(self):
        with mock.patch.dict(os.environ, {'SUDO_UID': '1000'}):
            self.assertEqual(launcher.trusted_accounts(), {0, 1000})
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(launcher.trusted_accounts(), {0})
        with mock.patch.object(launcher.os, 'geteuid', return_value=0), \
                mock.patch.object(sys, 'flags', mock.Mock(isolated=1, no_site=1)), \
                mock.patch.dict(os.environ, {'SUDO_UID': '1000'}), \
                mock.patch.object(launcher.os, 'stat', return_value=mock.Mock(st_uid=1001)):
            with self.assertRaisesRegex(SystemExit, 'belongs to UID 1001, not root or the account that ran sudo'):
                launcher.launch([])
        with mock.patch.dict(os.environ, {'SUDO_UID': '1000'}), \
                mock.patch.object(checkpoint, 'ROOT', mock.Mock(stat=lambda: mock.Mock(st_uid=1001))), \
                mock.patch.object(checkpoint, 'untrusted', return_value=None), \
                mock.patch.dict(os.environ):
            with self.assertRaisesRegex(checkpoint.ConfigError, 'checkout belongs to UID 1001'):
                checkpoint.harden_root()

    def test_the_runner_refuses_root_without_the_launcher_guard(self):
        with mock.patch.object(checkpoint.os, 'geteuid', return_value=0):
            with self.assertRaisesRegex(SystemExit, 'checkpoint1_launch.py'):
                checkpoint.main([])
            guard = launcher.CheckpointImportGuard({0})
            with self.assertRaisesRegex(SystemExit, 'checkpoint1_launch.py'):   # not installed, not -I -S
                checkpoint.main([], guard=guard)
        self.assertFalse(checkpoint.guarded(None))

    def test_git_and_the_record_go_to_the_sudo_account_not_the_folder_owner(self):
        with mock.patch.dict(os.environ, {'SUDO_UID': '1500', 'SUDO_GID': '1501'}):
            self.assertEqual(checkpoint.repository_owner(), (1500, 1501))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(checkpoint.repository_owner(), (0, 0))

class CleanupScopeTests(unittest.TestCase):
    """R1 P2-3 and P3-2: cleanup touches only the run's own object and files."""

    def test_an_event_naming_another_container_is_not_followed(self):
        other = deepcopy(REF)
        other['container'] = 'someone-elses'
        object_ref, problems = checkpoint.check_events([stored_record(object_ref=other)], [result_record()], [],
                                                       photo_id=PHOTO_ID, correlation_id=CORRELATION, binding=BINDING,
                                                       content=CONTENT, container='synthetic-private')
        self.assertIsNone(object_ref)
        self.assertIn('photo.stored names an object outside the configured container', problems)

    def probe(self, objects):
        """A StorageProbe against a loopback server holding `objects` {path: etag}."""
        def respond(handler):
            if handler.path == '/auth/v1.0':
                port = handler.server.server_address[1]
                return 200, {'X-Auth-Token': 'AUTH_tk' + 'a' * 32, 'X-Storage-Url': f'http://127.0.0.1:{port}/v1/AUTH_{ACCOUNT}'}
            path = handler.path.split(f'/v1/AUTH_{ACCOUNT}/', 1)[1]
            if path not in objects:
                return 404, {}
            if handler.command == 'DELETE':
                del objects[path]
                return 204, {}
            return 200, {'ETag': objects[path]}
        server = _Server(respond)
        self.addCleanup(server.close)
        return checkpoint.StorageProbe(server.url, identities()), server

    def test_cleanup_deletes_only_the_runs_own_object_in_the_configured_container(self):
        etag = REF['etag']
        objects = {f'synthetic-private/{PHOTO_ID}': etag, f'other/{PHOTO_ID}': etag,
                   'synthetic-private/someone-else': 'f' * 32}
        probe, server = self.probe(objects)
        with self.assertRaisesRegex(RuntimeError, 'outside the configured container'):
            probe.delete({'container': 'other', 'object_id': PHOTO_ID}, container='synthetic-private', etag=etag)
        with self.assertRaisesRegex(RuntimeError, "does not hold this run's photo"):
            probe.delete({'container': 'synthetic-private', 'object_id': 'someone-else'},
                         container='synthetic-private', etag=etag)
        self.assertTrue(probe.delete(REF, container='synthetic-private', etag=etag))
        self.assertEqual(set(objects), {f'other/{PHOTO_ID}', 'synthetic-private/someone-else'})
        touched = [(command, path) for command, path, _ in server.requests if 'other' in path or 'someone' in path]
        self.assertNotIn('DELETE', [command for command, _ in touched])
        self.assertFalse(any('/other/' in path for _, path in touched))   # refused before any request
        self.assertTrue(probe.delete(REF, container='synthetic-private', etag=etag))   # already gone

    @unittest.skipUnless(AS_ROOT, 'needs root on Linux')
    def test_leftovers_of_run_uids_in_scratch_folders_are_removed_without_following_links(self):
        uid = checkpoint.service_uids(['leftover'])['leftover']
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as outside:
            os.chmod(scratch, 0o1777)
            keep = Path(outside) / 'precious'
            keep.write_text('keep')
            run_dir = Path(scratch) / 'cirrus-s0219-run'
            run_dir.mkdir()
            os.chown(run_dir / '..' / 'cirrus-s0219-run', 0, 0)
            (run_dir / 'service-file').write_text('x')
            os.chown(run_dir / 'service-file', uid, uid)
            mine = Path(scratch) / 'left.tmp'
            mine.write_text('x')
            nested = Path(scratch) / 'shared' / 'deep'
            nested.mkdir(parents=True)
            (nested / 'cache').mkdir()
            (nested / 'cache' / 'blob').write_text('x')
            os.chown(nested / 'cache', uid, uid)
            link = Path(scratch) / 'link'
            link.symlink_to(keep)
            folder_link = Path(scratch) / 'folder-link'   # a link to a folder must not be emptied
            folder_link.symlink_to(outside)
            for path in (mine, link, folder_link):
                os.chown(path, uid, uid, follow_symlinks=False)
            other = Path(scratch) / 'not-ours'
            other.write_text('x')
            found = checkpoint.scratch_leftovers({uid}, run_dir, (scratch,))
            self.assertEqual(set(found), {str(mine), str(link), str(folder_link), str(nested / 'cache')})
            checkpoint.sweep_scratch({uid}, run_dir, (scratch,))
            self.assertEqual(checkpoint.scratch_leftovers({uid}, run_dir, (scratch,)), [])
            self.assertEqual(keep.read_text(), 'keep')
            self.assertTrue(other.exists() and (run_dir / 'service-file').exists() and nested.exists())


class DiagnosticsTests(unittest.TestCase):
    """R1 P3-1/P3-3 and Phase C token shapes."""
    RUN_KEY = 'key-reader-22-' + 'q' * 18

    def redactor(self):
        redact = checkpoint.swift.Redactor()
        redact.add(self.RUN_KEY)
        return redact

    def log_with_key_across(self, folder, *, size, boundary_from_end, filler, total=40_000):
        """A log whose last bytes are `filler` lines, with the run key straddling the position
        `boundary_from_end` characters before the end."""
        line = filler + '\n'
        text = line * (total // len(line))
        start = len(text) - boundary_from_end - len(self.RUN_KEY) // 2
        text = text[:start] + self.RUN_KEY + text[start + len(self.RUN_KEY):]
        path = Path(folder) / 'worker.log'
        path.write_text(text)
        return checkpoint.log_tail(path, self.redactor(), size=size)

    def assertNoFragment(self, shown):
        for cut in range(8, len(self.RUN_KEY)):
            self.assertNotIn(self.RUN_KEY[-cut:], shown)
            self.assertNotIn(self.RUN_KEY[:cut], shown)

    def test_a_secret_across_the_shown_cut_is_redacted_before_cutting(self):
        with tempfile.TemporaryDirectory() as folder:
            # A log shorter than the read window: nothing is dropped, so only redacting before
            # cutting keeps the key out.
            shown = self.log_with_key_across(folder, size=200, boundary_from_end=200, filler='c' * 49, total=1000)
        self.assertLessEqual(len(shown), 200)
        self.assertNoFragment(shown)

    def test_a_secret_across_the_read_window_start_is_dropped(self):
        """Many redactions shrink the window below `size`, so its first bytes would be shown."""
        with tempfile.TemporaryDirectory() as folder:
            size = 3000
            shown = self.log_with_key_across(folder, size=size, boundary_from_end=size + checkpoint.LOG_MARGIN,
                                             filler=self.RUN_KEY)
        self.assertIn('[REDACTED]', shown)
        self.assertNoFragment(shown)

    def test_keystone_tokens_and_secret_fields_are_redacted(self):
        redact = checkpoint.swift.Redactor()
        fernet = 'gAAAAAB' + 'Q' * 120
        for text, leftover in ((f'X-Subject-Token: {"d" * 32}', 'dddd'), (f'token {fernet} issued', 'QQQQ'),
                               ('{"application_credential_secret": "s3cr3t-value"}', 's3cr3t-value'),
                               ('password=hunter2-hunter2', 'hunter2'), ('"secret": "abc-def-ghi"', 'abc-def')):
            with self.subTest(text=text):
                self.assertNotIn(leftover, redact(text))
        self.assertEqual(redact('idempotency_key=s0219-idem-1'), 'idempotency_key=s0219-idem-1')

    def test_only_literal_loopback_addresses_may_use_plain_http(self):
        with self.assertRaises(checkpoint.swift.SwiftError):
            checkpoint.swift.SwiftClient('http://localhost:8080', {'user': 'a:b', 'key': 'k'})
        checkpoint.swift.SwiftClient('http://127.0.0.1:8080', {'user': 'a:b', 'key': 'k'})
        checkpoint.swift.SwiftClient('http://[::1]:8080', {'user': 'a:b', 'key': 'k'})

    def test_root_will_not_write_the_record_into_a_folder_others_control(self):
        with tempfile.TemporaryDirectory(dir='/tmp' if os.path.isdir('/tmp') else None) as folder:
            with mock.patch.object(checkpoint, 'repository_owner', return_value=(Path(folder).stat().st_uid, 0)):
                os.chmod(folder, 0o755)
                self.assertIsNone(checkpoint.record_folder_problem(Path(folder) / 'new' / 'record.json'))
                os.chmod(folder, 0o777)
                self.assertRegex(checkpoint.record_folder_problem(Path(folder) / 'new' / 'record.json'),
                                 'writable by group or others')
                os.chmod(folder, 0o1777)
                self.assertIsNone(checkpoint.record_folder_problem(Path(folder) / 'record.json'))
            with mock.patch.object(checkpoint.os, 'geteuid', return_value=0), \
                    mock.patch.object(checkpoint, 'guarded', return_value=True), \
                    mock.patch.object(checkpoint, 'record_folder_problem', return_value='x is writable'):
                with self.assertRaisesRegex(SystemExit, 'will not write the record there'):
                    checkpoint.main(['--record', str(Path(folder) / 'r.json')])


pg = checkpoint.pg
_identity_spec = importlib.util.spec_from_file_location(
    'checkpoint1_identity', ROOT / 'tests/integration/checkpoint1_identity.py')
identity_module = importlib.util.module_from_spec(_identity_spec)
_identity_spec.loader.exec_module(identity_module)
KEYS = {'uploader_key': 'u' * 32, 'reference_key': 'r' * 32}


class RealServicesTests(unittest.TestCase):
    """The SAIO rehearsal with the real #160 uploader and worker: throwaway PostgreSQL with
    least-privilege roles, a checkpoint-only bearer check and private copies of the models."""

    def load(self, config):
        return ConfigTests.load(self, config)

    def real(self):
        return json.loads((ROOT / 'tests/integration/checkpoint1.saio-real.json').read_text())

    def test_the_real_configuration_has_no_standins_and_is_never_evidence(self):
        config = self.load(self.real())
        self.assertFalse(any(s.get('standin') for s in config['services']))
        self.assertEqual(config['database'], {'kind': 'postgres'})
        self.assertIn('NOT S02-19 evidence', checkpoint.REHEARSAL_LABEL)
        with self.assertRaisesRegex(checkpoint.ConfigError, 'cannot use stand-ins'):
            self.load({**self.real(), 'evidence': True})

    def test_only_the_pinned_postgres_and_named_cirrus_copies_are_accepted(self):
        with self.assertRaisesRegex(checkpoint.ConfigError, 'pinned throwaway PostgreSQL'):
            self.load({**self.real(), 'database': {'kind': 'postgres', 'dsn': 'host=prod'}})
        for name in ('LD_PRELOAD', 'PYTHONPATH', 'CIRRUS_SWIFT_CREDENTIAL_FILE x', 'cirrus_models'):
            config = deepcopy(self.real())
            config['services'][1]['private_copy'] = {name: '/tmp'}
            with self.assertRaisesRegex(checkpoint.ConfigError, 'private_copy maps CIRRUS_'):
                self.load(config)

    def test_the_seed_refuses_values_that_are_not_contract_ids_or_safe_passwords(self):
        sql = pg.seed_sql(BINDING, **KEYS)
        self.assertIn(f"'{BINDING['session_id']}'", sql)
        # The uploading teacher owns the seeded session: the rehearsal's own, or the delivered one.
        from tests.integration import checkpoint1_identity
        self.assertEqual(pg.TEACHER, checkpoint1_identity.SUBJECT)
        self.assertIn(f"'{pg.TEACHER}', 's0219-seed');", sql)
        self.assertIn("'delivered-teacher', 's0219-seed');", pg.seed_sql(BINDING, teacher='delivered-teacher', **KEYS))
        with self.assertRaisesRegex(ValueError, 'teacher subject'):
            pg.seed_sql(BINDING, teacher="x'); DROP TABLE attendance.sessions; --", **KEYS)
        for field in ('session_id', 'module_id', 'snapshot_id'):
            with self.assertRaisesRegex(ValueError, 'not a contract Id'):
                pg.seed_sql({**BINDING, field: "x'); DROP TABLE attendance.sessions; --"}, **KEYS)
        for value in (True, 0, '1'):
            with self.assertRaisesRegex(ValueError, 'roster_version'):
                pg.seed_sql({**BINDING, 'roster_version': value}, **KEYS)
        for password in ("short", "q" * 20 + "'", "p" * 20 + " x"):
            with self.assertRaisesRegex(ValueError, 'URL-safe'):
                pg.seed_sql(BINDING, uploader_key=password, reference_key='r' * 32)
        self.assertEqual(pg.literal("a'b"), "'a''b'")

    def test_the_roles_get_only_what_the_upload_and_the_reference_probe_need(self):
        grants = pg.GRANTS.upper()
        for forbidden in ('DELETE', 'TRUNCATE', 'ALL PRIVILEGES', 'STUDENTS.', 'ROSTER_ROWS', 'SUPERUSER',
                          'CREATEROLE', 'CREATEDB', 'REFERENCES', 'TRIGGER'):
            self.assertNotIn(forbidden, grants)
        reference = [line for line in pg.GRANTS.splitlines() if line.strip().endswith(f'TO {pg.REFERENCE_ROLE};')]
        self.assertEqual(reference, [f'GRANT SELECT ON attendance.photo_objects TO {pg.REFERENCE_ROLE};'])
        self.assertIn('REVOKE ALL ON DATABASE', pg.GRANTS)
        # UPDATE only ever names the columns the attendance code changes.
        import re
        updates = {table: columns for columns, table in
                   re.findall(r'GRANT UPDATE \(([^)]*)\) ON attendance\.(\w+)', pg.GRANTS)}
        self.assertEqual(updates, {'sessions': 'revision, current_result_id',
                                   'photo_upload_requests': 'state, stored_at', 'outbox': 'published_at'})
        self.assertEqual(grants.count('UPDATE'), 3)   # no table-wide UPDATE anywhere

    def test_the_superuser_password_never_appears_on_a_command_line(self):
        value = 's' * 32
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(pg.subprocess, 'run') as run, \
                mock.patch.object(pg.shutil, 'which', return_value='/usr/bin/docker'):
            env_file = Path(folder) / 'postgres.env'
            seen = {}

            def docker_run(argv, **_kwargs):
                # While Docker runs, the file exists, root-only, holding the password.
                seen['mode'] = stat.S_IMODE(env_file.stat().st_mode)
                seen['text'] = env_file.read_text()
                if seen.get('fail'):
                    raise pg.subprocess.CalledProcessError(125, argv)
            run.side_effect = docker_run
            pg.start(folder, 'cirrus-s0219-pg-test', 5432, value)
            argv = run.call_args.args[0]
            self.assertFalse(any(value in arg for arg in argv))
            self.assertIn('127.0.0.1:5432:5432', argv)
            self.assertEqual(seen['mode'], 0o600)
            self.assertIn(f'POSTGRES_PASSWORD={value}', seen['text'])
            self.assertFalse(env_file.exists())   # deleted once `docker run` returns
            seen['fail'] = True
            with self.assertRaises(pg.subprocess.CalledProcessError):
                pg.start(folder, 'cirrus-s0219-pg-test', 5432, value)
            self.assertFalse(env_file.exists())   # also when it fails
            with self.assertRaisesRegex(ValueError, 'URL-safe'):
                pg.start(folder, 'cirrus-s0219-pg-test', 5432, "bad' password")
            self.assertFalse(env_file.exists())

    def test_the_dsn_names_the_role_and_loopback_address(self):
        self.assertEqual(pg.dsn('127.0.0.1:5555', pg.REFERENCE_ROLE, 'r' * 32),
                         f'host=127.0.0.1 port=5555 dbname=cirrus user={pg.REFERENCE_ROLE} '
                         f'password={"r" * 32} sslmode=disable connect_timeout=5')

    def bearer_env(self, **changes):
        from hashlib import sha256
        env = {'CIRRUS_SAIO_REHEARSAL': '1', 'CIRRUS_ATTENDANCE_PROJECT_ID': ACCOUNT,
               'CIRRUS_ATTENDANCE_BIND_HOST': '127.0.0.1',
               'CIRRUS_CHECKPOINT_BINDING': json.dumps(BINDING),
               'CIRRUS_CHECKPOINT_BEARER_SHA256': sha256(b'run-bearer').hexdigest()}
        env.update(changes)
        return {key: value for key, value in env.items() if value is not None}

    def test_the_checkpoint_bearer_check_refuses_to_load_outside_the_rehearsal(self):
        for changes in ({'CIRRUS_SAIO_REHEARSAL': None}, {'CIRRUS_SAIO_REHEARSAL': 'yes'},
                        {'CIRRUS_CHECKPOINT_BEARER_SHA256': 'run-bearer'},
                        {'CIRRUS_CHECKPOINT_BINDING': None}, {'CIRRUS_ATTENDANCE_PROJECT_ID': ''},
                        {'CIRRUS_ATTENDANCE_BIND_HOST': None}, {'CIRRUS_ATTENDANCE_BIND_HOST': '0.0.0.0'},
                        {'CIRRUS_ATTENDANCE_BIND_HOST': 'localhost'},
                        {'CIRRUS_ATTENDANCE_BIND_HOST': '10.0.0.5'}):
            with mock.patch.dict(os.environ, self.bearer_env(**changes), clear=True):
                with self.assertRaises(ValueError):
                    identity_module.build()

    def test_only_the_run_bearer_is_accepted_and_it_may_upload_to_the_run_module_only(self):
        from services.attendance.http import OPERATION
        from services.auth.http import verified_identity
        from services.auth.policy import Scope, allows, authenticate
        with mock.patch.dict(os.environ, self.bearer_env(), clear=True):
            validator = identity_module.build()
        for wrong in ('', 'run-bearer ', 'RUN-BEARER', 'other', None, b'run-bearer'):
            self.assertIsNone(validator.validate(wrong))
        identity = verified_identity(authenticate(['Bearer run-bearer'], validator))
        rule = OPERATION['x-authorization']
        self.assertTrue(allows(identity, rule, Scope(project_id=ACCOUNT, module_id=BINDING['module_id'])))
        self.assertFalse(allows(identity, rule, Scope(project_id=ACCOUNT, module_id='another-module')))
        self.assertFalse(allows(identity, rule, Scope(project_id='b' * 32, module_id=BINDING['module_id'])))
        self.assertEqual(identity.project_permissions, frozenset())
        self.assertEqual(identity.self_permissions, frozenset())
        from hashlib import sha256
        with mock.patch.dict(os.environ, self.bearer_env(CIRRUS_CHECKPOINT_BEARER_SHA256=sha256(b'').hexdigest()),
                             clear=True):
            self.assertIsNone(identity_module.build().validate(''))   # an empty bearer never passes

    def test_the_record_keeps_only_the_contract_failure_code_of_a_dlq_record(self):
        schema = json.loads((ROOT / 'contracts/kafka/v1/delivery.failed.schema.json').read_text())
        codes = schema['properties']['payload']['properties']['failure_code']['enum']
        self.assertEqual(checkpoint.DLQ_FAILURE_CODES, set(codes))
        failed = {'payload': {'failure_code': 'dependency_unavailable', 'source_offset': 0}}
        self.assertEqual(checkpoint.dlq_failure_code(json.dumps(failed).encode()), 'dependency_unavailable')
        for value in (b'not json', b'{}', json.dumps({'payload': {'failure_code': 'token abc'}}).encode()):
            self.assertEqual(checkpoint.dlq_failure_code(value), 'unreadable')

    def test_a_private_copy_takes_regular_files_only(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            with self.assertRaisesRegex(checkpoint.ConfigError, 'empty'):
                checkpoint.private_copy(source, Path(target) / 'a', 0)
            (Path(source) / 'model.onnx').write_bytes(b'weights')
            (Path(source) / 'link').symlink_to('/etc/shadow')
            with self.assertRaisesRegex(checkpoint.ConfigError, 'only regular files, not link'):
                checkpoint.private_copy(source, Path(target) / 'b', 0)
            (Path(source) / 'link').unlink()
            (Path(source) / 'nested').mkdir()
            with self.assertRaisesRegex(checkpoint.ConfigError, 'only regular files, not nested'):
                checkpoint.private_copy(source, Path(target) / 'c', 0)
            (Path(source) / 'nested').rmdir()
            with mock.patch.object(checkpoint, 'PRIVATE_COPY_LIMIT', 3):
                with self.assertRaisesRegex(checkpoint.ConfigError, 'larger than'):
                    checkpoint.private_copy(source, Path(target) / 'd', 0)

    def test_a_private_copy_checks_what_it_opened(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            models = Path(source) / 'models'
            models.mkdir()
            (models / 'model.onnx').write_bytes(b'weights')
            (Path(source) / 'linked').symlink_to(models)
            with self.assertRaisesRegex(checkpoint.ConfigError, 'must be a folder, not a link'):
                checkpoint.private_copy(Path(source) / 'linked', Path(target) / 'a', 0)
            os.link(models / 'model.onnx', Path(source) / 'second-name')
            with self.assertRaisesRegex(checkpoint.ConfigError, 'only regular files, not model.onnx'):
                checkpoint.private_copy(models, Path(target) / 'b', 0)   # two hard links
            os.unlink(Path(source) / 'second-name')
            os.mkfifo(models / 'pipe')   # refused without blocking on open
            with self.assertRaisesRegex(checkpoint.ConfigError, 'only regular files, not pipe'):
                checkpoint.private_copy(models, Path(target) / 'c', 0)
            os.unlink(models / 'pipe')
            real_mkdir = Path.mkdir

            def grow_then_mkdir(folder, *args, **kwargs):
                # Runs after every file was checked and before any is read: the file grows past
                # the limit, so copying its new size would break it.
                with open(models / 'model.onnx', 'ab') as handle:
                    handle.write(b'x' * 64)
                return real_mkdir(folder, *args, **kwargs)
            with mock.patch.object(checkpoint, 'PRIVATE_COPY_LIMIT', 16), \
                    mock.patch.object(Path, 'mkdir', grow_then_mkdir), \
                    self.assertRaisesRegex(checkpoint.ConfigError, 'changed while it was copied'):
                checkpoint.private_copy(models, Path(target) / 'd', os.getuid())
            (models / 'model.onnx').write_bytes(b'weights')
            copy = checkpoint.private_copy(models, Path(target) / 'e', os.getuid())
            self.assertEqual((copy / 'model.onnx').read_bytes(), b'weights')
            self.assertEqual(stat.S_IMODE((copy / 'model.onnx').stat().st_mode), 0o400)
            self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o500)

    @unittest.skipUnless(ISOLATED, ISOLATION_SKIP)
    def test_database_dsns_and_model_copies_are_private_to_their_service(self):
        services = [{'name': 'uploader', 'swift_identity': 'uploader'},
                    {'name': 'worker', 'swift_identity': 'reader',
                     'private_copy': {'CIRRUS_RECOGNITION_MODEL_CACHE': None}},
                    {'name': checkpoint.REFERENCE_PROBE}]
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as models:
            (Path(models) / 'model.onnx').write_bytes(b'weights')
            services[1]['private_copy']['CIRRUS_RECOGNITION_MODEL_CACHE'] = models
            run_dir = Path(folder)
            os.chmod(run_dir, 0o711)
            uids = checkpoint.service_uids([s['name'] for s in services])
            databases = {'uploader': 'host=127.0.0.1 user=up password=' + 'u' * 32,
                         checkpoint.REFERENCE_PROBE: 'host=127.0.0.1 user=ref password=' + 'r' * 32}
            prepared = checkpoint.prepare_services(run_dir, services, uids, identities(),
                                                   'https://127.0.0.1:1', None, databases)
            for name in ('uploader', checkpoint.REFERENCE_PROBE):
                dsn = Path(prepared[name]['env']['CIRRUS_DATABASE_DSN_FILE'])
                info = dsn.stat()
                self.assertEqual((info.st_uid, stat.S_IMODE(info.st_mode)), (uids[name], 0o400))
                self.assertEqual(dsn.read_text(), databases[name])
            self.assertNotIn('CIRRUS_DATABASE_DSN_FILE', prepared['worker']['env'])
            copy = Path(prepared['worker']['env']['CIRRUS_RECOGNITION_MODEL_CACHE'])
            self.assertEqual((copy.stat().st_uid, stat.S_IMODE(copy.stat().st_mode)), (uids['worker'], 0o500))
            model = copy / 'model.onnx'
            self.assertEqual((model.stat().st_uid, stat.S_IMODE(model.stat().st_mode), model.read_bytes()),
                             (uids['worker'], 0o400, b'weights'))
            self.assertEqual(checkpoint.check_isolation(prepared, {}, run_dir), [])
            leaked = Path(prepared['uploader']['env']['CIRRUS_DATABASE_DSN_FILE'])
            os.chmod(leaked.parent, 0o711)   # both guards opened: the folder and the file
            os.chmod(leaked, 0o444)
            self.assertIn('worker can read services/uploader/database.dsn',
                          checkpoint.check_isolation(prepared, {}, run_dir))



if __name__ == '__main__':
    unittest.main()
