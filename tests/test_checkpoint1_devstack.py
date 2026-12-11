"""S02-19 phase C, offline: the delivered-credential intake, the runner's own Keystone login, the
HTTPS preflight and the access matrix, against a fake Keystone + Swift served over real TLS from
a per-test CA (openssl). The live DevStack run (`make checkpoint1-devstack`) needs the real cloud."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('checkpoint1', ROOT / 'tests/integration/checkpoint1.py')
checkpoint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checkpoint)
swift, devstack = checkpoint.swift, checkpoint.devstack

PROJECT = 'b' * 32
ROLES = {'uploader': 'cirrus-swift-uploader', 'reader': 'cirrus-swift-reader', 'cleanup': 'cirrus-swift-cleanup'}
CONTAINER = 'cirrus-photos'
IDS = {'uploader': '1' * 32, 'reader': '2' * 32, 'cleanup': '3' * 32, 'teacher': '4' * 32}
CREDENTIAL_KEYS = {role: f'{role}-Secret-{index}x' * 2 for index, role in enumerate(IDS)}


class FakeCloud:
    """Keystone v3 (application credentials) and Swift with keystoneauth-like rules, over TLS.
    `faults` switches single behaviours off or on to show each check catches them."""

    def __init__(self, server_dir):
        self.faults, self.objects, self.tokens = set(), {}, {}
        cloud = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body=b'', headers=None):
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.rstrip('/') == '/identity/v3':
                    scheme = 'http' if 'http_links' in cloud.faults else 'https'
                    doc = {'version': {'id': 'v3.14', 'links': [{'rel': 'self', 'href': f'{scheme}://127.0.0.1/identity/v3/'}]}}
                    return self.reply(200, json.dumps(doc).encode())
                return self.swift('GET')

            def do_HEAD(self):
                return self.swift('HEAD')

            def do_PUT(self):
                return self.swift('PUT')

            def do_DELETE(self):
                return self.swift('DELETE')

            def do_POST(self):
                if self.path != '/identity/v3/auth/tokens':
                    return self.reply(404)
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                given = body['auth']['identity']['application_credential']
                role = next((r for r, i in IDS.items() if i == given['id'] and CREDENTIAL_KEYS[r] == given['secret']), None)
                if 'redirect' in cloud.faults:
                    return self.reply(307, headers={'Location': 'https://127.0.0.1:1/elsewhere'})
                if role is None:
                    return self.reply(401)
                issued = f'gAAAAA{role}' + 'T' * 60
                cloud.tokens[issued] = role
                names = {'teacher': ['member']}.get(role, [ROLES.get(role)])
                if 'extra_role' in cloud.faults:
                    names = names + ['member']
                project = 'c' * 32 if 'wrong_project' in cloud.faults else PROJECT
                methods = ['password'] if 'password_method' in cloud.faults else ['application_credential']
                doc = {'token': {'project': {'id': project}, 'methods': methods,
                                 'roles': [{'name': n} for n in names]}}
                return self.reply(200 if 'status_200' in cloud.faults else 201, json.dumps(doc).encode(),
                                  {'X-Subject-Token': issued})

            def swift(self, method):
                prefix = f'/v1/AUTH_{PROJECT}/'
                if not self.path.startswith(prefix):
                    return self.reply(404)
                container, _, name = self.path[len(prefix):].partition('/')
                role = cloud.tokens.get(self.headers.get('X-Auth-Token'))
                if role is None:
                    return self.reply(401)
                if container != CONTAINER:
                    return self.reply(404 if 'account_wide' in cloud.faults else 403)
                allowed = {'uploader': {'PUT', 'GET', 'HEAD'}, 'reader': {'GET', 'HEAD'},
                           'cleanup': {'GET', 'HEAD', 'DELETE'}}[role]
                if 'uploader_delete' in cloud.faults and role == 'uploader':
                    allowed = allowed | {'DELETE'}
                if 'reader_writes' in cloud.faults and role == 'reader':
                    allowed = allowed | {'PUT'}
                if method not in allowed:
                    return self.reply(403)
                if method == 'PUT':
                    data = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                    if name in cloud.objects:
                        return self.reply(412)
                    cloud.objects[name] = data
                    return self.reply(201)
                if name not in cloud.objects:
                    return self.reply(404)
                if method == 'DELETE':
                    if 'delete_noop' not in cloud.faults:
                        del cloud.objects[name]
                    return self.reply(204)
                data = cloud.objects[name] + (b'!' if 'altered_read' in cloud.faults else b'')
                return self.reply(200, data if method == 'GET' else b'')

        self.server = QuietServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(server_dir / 'server.crt'), str(server_dir / 'server.key'))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass   # the TLS-handshake checks hang up without a request, on purpose


def closed_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tls = Path(tempfile.mkdtemp())
        cls.ca, server_dir = swift.make_tls(cls.tls)
        cls.cloud = FakeCloud(server_dir)
        cls.auth_url = f'https://127.0.0.1:{cls.cloud.port}/identity/v3'
        cls.storage_url = f'https://127.0.0.1:{cls.cloud.port}/v1/AUTH_{PROJECT}'

    @classmethod
    def tearDownClass(cls):
        cls.cloud.close()
        shutil.rmtree(cls.tls)

    def setUp(self):
        self.cloud.faults, self.cloud.objects = set(), {}

    def credential(self, role):
        return {'auth_type': 'v3applicationcredential', 'auth_url': self.auth_url,
                'application_credential_id': IDS[role], 'application_credential_secret': CREDENTIAL_KEYS[role]}

    def endpoint(self, **changes):
        document = {'auth_url': self.auth_url, 'storage_url': self.storage_url, 'project_id': PROJECT,
                    'plain_http': [f'http://127.0.0.1:{closed_port()}']}
        document.update(changes)
        return document

    def deliver(self, folder, endpoint=None, **files):
        """A delivered folder as R2 would make it: 0700, files 0400, owned by this account."""
        folder = Path(folder)
        folder.mkdir(mode=0o700)
        contents = {'endpoint.json': json.dumps(endpoint or self.endpoint()), 'ca.pem': self.ca.read_text(),
                    **{f'{role}.json': json.dumps(self.credential(role)) for role in IDS}}
        contents.update(files)
        for name, text in contents.items():
            if text is None:
                continue
            path = folder / name
            path.write_text(text)
            path.chmod(0o400)
        return folder


class DeliveryTests(Base):
    def test_a_correct_delivery_is_read(self):
        with tempfile.TemporaryDirectory() as parent:
            delivery = devstack.read_delivery(self.deliver(Path(parent) / 'd'), os.getuid())
            self.assertEqual(delivery.project_id, PROJECT)
            self.assertEqual(delivery.storage_url, self.storage_url)
            self.assertEqual(set(delivery.credentials), set(IDS))
            self.assertEqual(sorted(delivery.secrets()), sorted(CREDENTIAL_KEYS.values()))
            self.assertEqual(delivery.hosts(), ['127.0.0.1'])

    def test_the_folder_must_be_private_and_not_a_link(self):
        with tempfile.TemporaryDirectory() as parent:
            folder = self.deliver(Path(parent) / 'd')
            folder.chmod(0o750)
            with self.assertRaisesRegex(devstack.DeliveryError, 'no group or other access'):
                devstack.read_delivery(folder, os.getuid())
            folder.chmod(0o700)
            (Path(parent) / 'link').symlink_to(folder)
            with self.assertRaisesRegex(devstack.DeliveryError, 'a link'):
                devstack.read_delivery(Path(parent) / 'link', os.getuid())
            if os.getuid() != 0:   # root's own folder is always trusted
                with self.assertRaisesRegex(devstack.DeliveryError, 'owned by root or the sudo account'):
                    devstack.read_delivery(folder, os.getuid() + 1)

    def test_each_file_must_be_private_regular_and_single_linked(self):
        with tempfile.TemporaryDirectory() as parent:
            folder = self.deliver(Path(parent) / 'd')
            (folder / 'reader.json').chmod(0o644)
            with self.assertRaisesRegex(devstack.DeliveryError, 'reader.json must be owned like the folder, mode 0400'):
                devstack.read_delivery(folder, os.getuid())
            (folder / 'reader.json').chmod(0o400)
            os.link(folder / 'reader.json', Path(parent) / 'second-name')
            with self.assertRaisesRegex(devstack.DeliveryError, 'reader.json must be a regular file with one link'):
                devstack.read_delivery(folder, os.getuid())
            os.unlink(Path(parent) / 'second-name')
            (folder / 'cleanup.json').unlink()
            (folder / 'cleanup.json').symlink_to(folder / 'reader.json')
            with self.assertRaisesRegex(devstack.DeliveryError, 'cleanup.json is missing or is a link'):
                devstack.read_delivery(folder, os.getuid())

    def test_the_folder_holds_exactly_the_expected_files(self):
        with tempfile.TemporaryDirectory() as parent:
            folder = self.deliver(Path(parent) / 'a', **{'notes.txt': 'x'})
            with self.assertRaisesRegex(devstack.DeliveryError, 'must hold exactly'):
                devstack.read_delivery(folder, os.getuid())
            folder = self.deliver(Path(parent) / 'b', **{'teacher.json': None})
            with self.assertRaisesRegex(devstack.DeliveryError, 'must hold exactly'):
                devstack.read_delivery(folder, os.getuid())

    def test_endpoints_must_be_https_and_match_the_project(self):
        cases = [({'auth_url': self.auth_url.replace('https', 'http')}, 'auth_url must use HTTPS'),
                 ({'auth_url': self.auth_url[:-3]}, 'auth_url must end in /v3'),
                 ({'storage_url': self.storage_url.replace(PROJECT, 'c' * 32)}, 'storage_url must end in'),
                 ({'storage_url': 'https://user' + ':pw@127.0.0.1/v1/AUTH_' + PROJECT}, 'plain https URL'),
                 ({'project_id': 'B' * 32}, 'project_id must be'),
                 ({'plain_http': []}, 'plain_http must list'),
                 ({'plain_http': ['https://127.0.0.1:1']}, 'http:// URLs'),
                 ({'extra': 1}, 'exactly auth_url')]
        for index, (changes, message) in enumerate(cases):
            with self.subTest(message), tempfile.TemporaryDirectory() as parent:
                folder = self.deliver(Path(parent) / f'd{index}', endpoint=self.endpoint(**changes))
                with self.assertRaisesRegex(devstack.DeliveryError, message):
                    devstack.read_delivery(folder, os.getuid())

    def test_credentials_are_checked_and_never_reused_or_shown(self):
        bad = dict(self.credential('reader'), auth_url='https://127.0.0.1:1/identity/v3')
        reused = dict(self.credential('cleanup'), application_credential_id=IDS['uploader'])
        spaced = dict(self.credential('teacher'), application_credential_secret='has a space in it')
        tempauth = {'auth_type': 'v1tempauth', 'auth_url': self.auth_url, 'user': 'a:b', 'key': 'k' * 20}
        cases = [({'reader.json': json.dumps(bad)}, 'auth_url must be the one in endpoint.json'),
                 ({'cleanup.json': json.dumps(reused)}, 'its own application credential'),
                 ({'teacher.json': json.dumps(spaced)}, 'unexpected shape'),
                 ({'uploader.json': json.dumps(tempauth)}, 'exactly a v3applicationcredential'),
                 ({'uploader.json': '{not json'}, 'not valid JSON'),
                 ({'ca.pem': self.ca.read_text() + '-----BEGIN ' + 'PRIVATE KEY-----\n'}, 'never a key')]
        for index, (files, message) in enumerate(cases):
            with self.subTest(message), tempfile.TemporaryDirectory() as parent:
                folder = self.deliver(Path(parent) / f'd{index}', **files)
                with self.assertRaisesRegex(devstack.DeliveryError, message) as caught:
                    devstack.read_delivery(folder, os.getuid())
                for secret in CREDENTIAL_KEYS.values():
                    self.assertNotIn(secret, str(caught.exception))


class KeystoneTests(Base):
    def token(self, role='reader', expected=ROLES['reader'], redactor=None):
        return swift.keystone_token(self.credential(role), project_id=PROJECT, role=expected,
                                    context=swift.tls_context(str(self.ca)), redactor=redactor)

    def test_a_scoped_application_credential_token_with_its_one_role(self):
        redactor = swift.Redactor()
        issued = self.token(redactor=redactor)
        self.assertTrue(issued.startswith('gAAAAAreader'))
        self.assertIn(issued, redactor.secrets)   # by value, not only by the Fernet pattern

    def test_every_scope_mismatch_is_refused(self):
        for fault, message in (('wrong_project', 'expected project'), ('password_method', 'expected project'),
                               ('extra_role', 'exactly the cirrus-swift-reader role'),
                               ('status_200', 'HTTP 200'), ('redirect', 'redirects are refused')):
            with self.subTest(fault):
                self.cloud.faults = {fault}
                with self.assertRaisesRegex(swift.SwiftError, message):
                    self.token()

    def test_a_wrong_secret_or_role_name_is_refused(self):
        wrong = dict(self.credential('reader'), application_credential_secret='Wrong-Secret-xx')
        with self.assertRaisesRegex(swift.SwiftError, 'HTTP 401'):
            swift.keystone_token(wrong, project_id=PROJECT, context=swift.tls_context(str(self.ca)))
        with self.assertRaisesRegex(swift.SwiftError, 'exactly the cirrus-swift-reader role'):
            self.token('uploader')

    def test_only_https_and_the_delivered_ca(self):
        plain = dict(self.credential('reader'), auth_url=self.auth_url.replace('https', 'http'))
        with self.assertRaisesRegex(swift.SwiftError, 'must be HTTPS'):
            swift.keystone_token(plain, project_id=PROJECT)
        with self.assertRaises(OSError):   # the system store does not know the run's CA
            swift.keystone_token(self.credential('reader'), project_id=PROJECT, context=swift.tls_context(None))

    def test_the_swift_client_uses_the_configured_storage_url(self):
        with self.assertRaisesRegex(swift.SwiftError, 'AUTH_<project_id>'):
            swift.KeystoneSwiftClient(self.credential('reader'), storage_url=self.storage_url.replace(PROJECT, 'c' * 32),
                                      project_id=PROJECT, role=ROLES['reader'], cafile=str(self.ca))
        client = swift.KeystoneSwiftClient(self.credential('uploader'), storage_url=self.storage_url,
                                           project_id=PROJECT, role=ROLES['uploader'], cafile=str(self.ca))
        self.assertEqual(client.request('PUT', CONTAINER, 'x', data=b'1')[0], 201)
        self.assertEqual(client.storage_url, self.storage_url)


class PreflightTests(Base):
    def delivery(self, parent, **endpoint):
        return devstack.read_delivery(self.deliver(Path(parent) / 'd', endpoint=self.endpoint(**endpoint)), os.getuid())

    def clients(self):
        return {role: swift.KeystoneSwiftClient(self.credential(role), storage_url=self.storage_url, project_id=PROJECT,
                                                role=ROLES[role], cafile=str(self.ca)) for role in ROLES}

    def test_the_endpoint_checks_pass_on_a_correct_setup(self):
        with tempfile.TemporaryDirectory() as parent:
            results, problems = devstack.check_endpoints(self.delivery(parent))
        self.assertEqual(problems, [])
        self.assertEqual(results['plain_http'], 'refused')
        self.assertEqual(results['keystone_https'], 'ok')
        self.assertEqual(results['swift_tls'], {'delivered_ca': 'verified', 'system_store_only': 'certificate refused',
                                                'wrong_name': 'certificate refused'})

    def test_plain_http_that_answers_and_http_links_fail(self):
        class Plain(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass
        plain = ThreadingHTTPServer(('127.0.0.1', 0), Plain)
        threading.Thread(target=plain.serve_forever, daemon=True).start()
        try:
            self.cloud.faults = {'http_links'}
            with tempfile.TemporaryDirectory() as parent:
                _, problems = devstack.check_endpoints(
                    self.delivery(parent, plain_http=[f'http://127.0.0.1:{plain.server_address[1]}']))
        finally:
            plain.shutdown()
            plain.server_close()
        self.assertTrue(any('plain-HTTP URLs refused' in p for p in problems))
        self.assertTrue(any('https-only links' in p for p in problems))

    def test_a_certificate_the_system_store_trusts_or_another_ca_fails(self):
        with tempfile.TemporaryDirectory() as parent:
            delivery = self.delivery(parent)
            (Path(parent) / 'other').mkdir()
            other_ca, _ = swift.make_tls(Path(parent) / 'other')
            delivery.ca_file = other_ca
            _, problems = devstack.check_endpoints(delivery)
            self.assertTrue(any('not verified with the delivered CA' in p for p in problems))
            with mock.patch.object(devstack, 'tls_handshake', return_value='verified'):
                _, problems = devstack.check_endpoints(self.delivery(tempfile.mkdtemp(dir=parent)))
        self.assertTrue(any('refused without the delivered CA' in p for p in problems))
        self.assertTrue(any('outside the certificate' in p for p in problems))

    def test_the_access_matrix_passes_and_cleans_up(self):
        results, problems, uploader_delete = devstack.run_matrix(self.clients(), CONTAINER, 'r1')
        self.assertEqual(problems, [])
        self.assertEqual(uploader_delete, 'denied')
        self.assertEqual(results['anonymous read refused'], 401)
        self.assertEqual(self.cloud.objects, {})

    def test_an_uploader_delete_is_recorded_not_hidden(self):
        self.cloud.faults = {'uploader_delete'}
        results, problems, uploader_delete = devstack.run_matrix(self.clients(), CONTAINER, 'r2')
        self.assertEqual(problems, [])
        self.assertTrue(uploader_delete.startswith('ALLOWED (known gap'))
        self.assertEqual(results['cleanup deletes'], 404)

    def test_too_much_access_fails_the_matrix(self):
        for fault, step in (('reader_writes', 'reader write refused'), ('altered_read', 'different bytes'),
                            ('account_wide', 'reader other container refused')):
            with self.subTest(fault):
                self.cloud.faults, self.cloud.objects = {fault}, {}
                _, problems, _ = devstack.run_matrix(self.clients(), CONTAINER, f'r-{fault}')
                self.assertTrue(any(step in p for p in problems), problems)

    def test_the_runner_preflight_end_to_end(self):
        record, redact = {'problems': []}, swift.Redactor()
        cleanup = checkpoint.Cleanup({}, redact)
        config = {'storage': {'container': CONTAINER, 'roles': ROLES}}
        with tempfile.TemporaryDirectory() as parent:
            delivery = self.delivery(parent)
            for value in delivery.secrets():
                redact.add(value)
            clients, bearer, project = checkpoint.devstack_preflight(delivery, config, record, cleanup, 'r3',
                                                                     redact, lambda line: None)
        self.assertEqual(project, PROJECT)
        self.assertTrue(bearer.startswith('gAAAAAteacher'))
        self.assertEqual(record['preflight']['tokens'], 'ok')
        self.assertEqual(record['preflight']['uploader_delete'], 'denied')
        self.assertEqual(set(clients), set(ROLES))
        self.assertEqual(cleanup.run(), [])
        self.assertEqual(cleanup.results['preflight_objects'], 'ok')
        self.assertFalse(redact.leaks(json.dumps(record)))

    def test_a_preflight_object_left_behind_fails_the_cleanup(self):
        record, redact = {'problems': []}, swift.Redactor()
        cleanup = checkpoint.Cleanup({}, redact)
        with tempfile.TemporaryDirectory() as parent:
            checkpoint.devstack_preflight(self.delivery(parent), {'storage': {'container': CONTAINER, 'roles': ROLES}},
                                          record, cleanup, 'r5', redact, lambda line: None)
        self.cloud.objects['s0219-preflight-r5-a'] = b'left'
        self.cloud.faults = {'delete_noop'}   # Swift says 204 but the object stays
        self.assertTrue(cleanup.run())
        self.assertNotEqual(cleanup.results['preflight_objects'], 'ok')

    def test_a_failed_matrix_stops_the_run_before_anything_starts(self):
        self.cloud.faults = {'reader_writes'}
        record = {'problems': []}
        cleanup = checkpoint.Cleanup({}, swift.Redactor())
        with tempfile.TemporaryDirectory() as parent, self.assertRaisesRegex(RuntimeError, 'access matrix failed'):
            checkpoint.devstack_preflight(self.delivery(parent), {'storage': {'container': CONTAINER, 'roles': ROLES}},
                                          record, cleanup, 'r4', swift.Redactor(), lambda line: None)
        self.assertTrue(record['problems'])
        cleanup.run()
        self.assertEqual(self.cloud.objects, {})   # the probe object the reader wrote is removed too


class DevstackConfigTests(unittest.TestCase):
    def config(self, **env):
        config = json.loads((ROOT / 'tests/integration/checkpoint1.devstack.json').read_text())
        config['services'][0]['env']['CIRRUS_ATTENDANCE_AUTH_FACTORY'] = 'services.auth.keystone:build'
        config['services'][0]['env'].update(env)
        return config

    def load(self, config):
        with tempfile.NamedTemporaryFile('w', suffix='.json') as handle:
            json.dump(config, handle)
            handle.flush()
            return checkpoint.load_config(handle.name)

    def test_the_committed_config_waits_for_the_real_validator(self):
        with self.assertRaisesRegex(checkpoint.ConfigError, 'rehearsal-only setting in a DevStack run'):
            checkpoint.load_config(ROOT / 'tests/integration/checkpoint1.devstack.json')
        self.assertTrue(self.load(self.config())['evidence'])

    def test_rehearsal_settings_are_refused(self):
        for env in ({'CIRRUS_SAIO_REHEARSAL': '1'},
                    {'CIRRUS_ATTENDANCE_AUTH_FACTORY': 'tests.integration.checkpoint1_identity:build'}):
            with self.subTest(env), self.assertRaisesRegex(checkpoint.ConfigError, 'rehearsal-only'):
                self.load(self.config(**env))

    def test_roles_and_identities_must_match_the_storage(self):
        config = self.config()
        del config['storage']['roles']['cleanup']
        with self.assertRaisesRegex(checkpoint.ConfigError, 'needs "roles"'):
            self.load(config)
        config = self.config()
        config['identities'] = 'generate'
        with self.assertRaisesRegex(checkpoint.ConfigError, 'takes external identities'):
            self.load(config)
        saio = json.loads((ROOT / 'tests/integration/checkpoint1.saio-real.json').read_text())
        saio['identities'] = 'external'
        with self.assertRaisesRegex(checkpoint.ConfigError, 'takes external identities'):
            self.load(saio)

    def test_a_devstack_run_needs_the_delivered_folder(self):
        with self.assertRaisesRegex(checkpoint.ConfigError, '--credentials DIR'):
            checkpoint.run(self.load(self.config()), kafka=None, record_path=Path('/nonexistent/r.json'))


if __name__ == '__main__':
    unittest.main()
