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
SERVICE_PROJECT = 'e' * 32
ROLES = {'uploader': 'cirrus-swift-uploader', 'reader': 'cirrus-swift-reader', 'cleanup': 'cirrus-swift-cleanup'}
CONTAINER = 'cirrus-photos'
# Application credentials: the three storage roles and the uploader's validation credential.
IDS = {'uploader': '1' * 32, 'reader': '2' * 32, 'cleanup': '3' * 32, 'validator': '5' * 32}
CREDENTIAL_KEYS = {role: f'{role}-Secret-{index}x' * 2 for index, role in enumerate(IDS)}
# The synthetic teacher: a Keystone user with a password login and the module role on PROJECT.
TEACHER_USER, TEACHER_KEY, TEACHER_ROLE = 'd' * 32, 'Teacher-Secret-9x' * 2, 'teacher'
MODULE_SCOPE = {'teacher': {'module_id': 'synthetic-module', 'role': TEACHER_ROLE},
                'keystone_validator': {'factory': 'services.auth.keystone:live_attendance_validator',
                                       'service_project_id': SERVICE_PROJECT}}


class FakeCloud:
    """Keystone v3 (application credentials, the teacher's password login, token validation)
    and Swift with keystoneauth-like rules, over TLS. `faults` switches single behaviours off or
    on to show each check catches them."""

    def __init__(self, server_dir):
        self.faults, self.objects, self.tokens, self.expired = set(), {}, {}, set()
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
                caller = cloud.tokens.get(self.headers.get('X-Auth-Token'))
                if self.path == '/identity/v3/auth/tokens':
                    # identity:validate_token: the service role may validate (unless the fault
                    # 'validate_forbidden' stands for a deployed policy that does not allow it).
                    if caller is None:
                        return self.reply(401)
                    if caller != 'validator' or 'validate_forbidden' in cloud.faults:
                        return self.reply(403)
                    if cloud.tokens.get(self.headers.get('X-Subject-Token')) != 'teacher':
                        return self.reply(404)
                    doc = {'token': {'user': {'id': TEACHER_USER}, 'methods': ['password'],
                                     'project': {'id': PROJECT}, 'roles': [{'name': TEACHER_ROLE}]}}
                    return self.reply(200, json.dumps(doc).encode())
                if self.path == f'/identity/v3/users/{TEACHER_USER}/groups':
                    if caller != 'validator' or 'groups_forbidden' in cloud.faults:
                        return self.reply(403)
                    groups = [] if 'missing_membership' in cloud.faults else [{'id': 'e' * 32}]
                    return self.reply(200, json.dumps({'groups': groups, 'links': {'next': None}}).encode())
                if self.path == f'/identity/v3/projects/{PROJECT}/groups/{'e' * 32}/roles':
                    if caller != 'validator' or 'roles_forbidden' in cloud.faults:
                        return self.reply(403)
                    roles = [] if 'missing_assignment' in cloud.faults else [{'id': 'f' * 32, 'name': 'teacher'}]
                    return self.reply(200, json.dumps({'roles': roles, 'links': {'next': None}}).encode())
                if self.path == '/identity/v3/users':
                    if caller is None:
                        return self.reply(401)
                    return self.reply(200 if 'validator_lists_users' in cloud.faults else 403, b'{"users": []}')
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
                if 'redirect' in cloud.faults:
                    return self.reply(307, headers={'Location': 'https://127.0.0.1:1/elsewhere'})
                identity = body['auth']['identity']
                if identity['methods'] == ['password']:
                    return self.teacher_login(identity['password']['user'], body['auth'].get('scope'))
                given = identity['application_credential']
                role = next((r for r, i in IDS.items() if i == given['id'] and CREDENTIAL_KEYS[r] == given['secret']), None)
                if role is None:
                    return self.reply(401)
                issued = f'gAAAAA{role}{len(cloud.tokens):04d}' + 'T' * 56   # a new token per login
                cloud.tokens[issued] = role
                names = ['service'] if role == 'validator' else [ROLES.get(role)]
                if 'extra_role' in cloud.faults:
                    names = names + ['member']
                project = SERVICE_PROJECT if role == 'validator' else PROJECT
                project = 'c' * 32 if 'wrong_project' in cloud.faults else project
                methods = ['password'] if 'password_method' in cloud.faults else ['application_credential']
                doc = {'token': {'project': {'id': project}, 'methods': methods,
                                 'roles': [{'name': n} for n in names]}}
                return self.reply(200 if 'status_200' in cloud.faults else 201, json.dumps(doc).encode(),
                                  {'X-Subject-Token': issued})

            def teacher_login(self, user, scope):
                if user.get('id') != TEACHER_USER or user.get('password') != TEACHER_KEY:
                    return self.reply(401)
                faults = cloud.faults
                issued = f'gAAAAAteacher{len(cloud.tokens):04d}' + 'T' * 56
                cloud.tokens[issued] = 'teacher'
                roles = ['reader'] if 'teacher_no_role' in faults else [TEACHER_ROLE, 'reader']   # reader: implied
                doc = {'token': {'user': {'id': 'f' * 32 if 'teacher_other_user' in faults else TEACHER_USER},
                                 'project': {'id': 'c' * 32 if 'teacher_wrong_project' in faults
                                             else scope['project']['id']},
                                 'methods': ['application_credential'] if 'teacher_appcred' in faults else ['password'],
                                 'roles': [{'name': n} for n in roles]}}
                if 'teacher_appcred_section' in faults:
                    doc['token']['application_credential'] = {'id': '9' * 32}
                return self.reply(201, json.dumps(doc).encode(), {'X-Subject-Token': issued})

            def swift(self, method):
                if self.path.startswith('/swift/v1/'):
                    self.path = self.path[len('/swift'):]   # DevStack's Apache mount
                prefix = f'/v1/AUTH_{PROJECT}/'
                if not (self.path + '/').startswith(prefix):
                    return self.reply(404)
                container, _, name = self.path[len(prefix):].partition('/')
                given = self.headers.get('X-Auth-Token')
                role = cloud.tokens.get(given)
                if role in ('teacher', 'validator'):
                    # No role on the account (the validator's token is for another project):
                    # keystoneauth answers 403; 'validator_swift' lets it in.
                    allowed = ((role == 'validator' and 'validator_swift' in cloud.faults)
                               or (role == 'teacher' and 'teacher_swift' in cloud.faults))
                    return self.reply(200 if allowed else 403)
                # 'expire_reader': the reader's tokens expire right after its first read (a
                # new login would get a working one). 'reject_cleanup': Keystone issues the
                # cleanup token but Swift's middleware never accepts it. Both answer 401, the
                # same code an access rule gives.
                if role is None or given in cloud.expired or ('reject_cleanup' in cloud.faults and role == 'cleanup'):
                    return self.reply(401)
                if 'expire_reader' in cloud.faults and role == 'reader' and method == 'GET':
                    cloud.expired |= {token for token, owner in cloud.tokens.items() if owner == 'reader'}
                # Default: Keystone access rules (a request outside them: 401 from the
                # middleware). 'acl': container ACLs only (403), where a write ACL also
                # allows DELETE and the cleanup account needs write access to delete.
                acl = 'acl' in cloud.faults
                refusal = 403 if acl else 401
                if container != CONTAINER:
                    return self.reply(404 if 'account_wide' in cloud.faults else refusal)
                allowed = {role: set(methods) for role, methods in devstack.ACCESS_RULES.items()}[role]
                if acl and role in ('uploader', 'cleanup'):
                    allowed = allowed | {'PUT', 'GET', 'HEAD', 'DELETE'}
                if 'uploader_delete' in cloud.faults and role == 'uploader':
                    allowed = allowed | {'DELETE'}
                if 'reader_writes' in cloud.faults and role == 'reader':
                    allowed = allowed | {'PUT'}
                if 'acl_403' in cloud.faults:
                    refusal = 403
                if method not in allowed:
                    return self.reply(refusal)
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
        self.cloud.faults, self.cloud.objects, self.cloud.expired = set(), {}, set()

    def credential(self, role):
        return {'auth_type': 'v3applicationcredential', 'auth_url': self.auth_url,
                'application_credential_id': IDS[role], 'application_credential_secret': CREDENTIAL_KEYS[role]}

    def teacher(self, **changes):
        fields = {'auth_type': 'v3password', 'auth_url': self.auth_url, 'user_id': TEACHER_USER}
        return {**fields, 'user_secret': TEACHER_KEY, **changes}

    def deliver_validator(self, folder, document=None, **files):
        """The validator folder: 0700 with exactly validator.json (0400)."""
        folder = Path(folder)
        folder.mkdir(mode=0o700)
        contents = {'validator.json': json.dumps(document or self.credential('validator')), **files}
        for name, text in contents.items():
            path = folder / name
            path.write_text(text)
            path.chmod(0o400)
        return folder

    def endpoint(self, **changes):
        document = {'auth_url': self.auth_url, 'storage_url': self.storage_url, 'project_id': PROJECT,
                    'plain_http': ['http://127.0.0.1:80']}
        document.update(changes)
        return document

    def deliver(self, folder, endpoint=None, **files):
        """A delivered folder as R2 would make it: 0700, files 0400, owned by this account."""
        folder = Path(folder)
        folder.mkdir(mode=0o700)
        contents = {'endpoint.json': json.dumps(endpoint or self.endpoint()), 'ca.pem': self.ca.read_text(),
                    **{f'{role}.json': json.dumps(self.credential(role)) for role in ROLES},
                    'teacher.json': json.dumps(self.teacher())}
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
            self.assertEqual(set(delivery.credentials), {*ROLES, 'teacher'})
            self.assertEqual(sorted(delivery.secrets()), sorted([*(CREDENTIAL_KEYS[r] for r in ROLES), TEACHER_KEY]))
            self.assertEqual(delivery.credentials['teacher']['auth_type'], 'v3password')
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
                 ({'auth_url': self.auth_url[:-3]}, 'auth_url must use /v3 or /identity/v3'),
                 ({'auth_url': self.auth_url.replace('/identity/v3', '/keystone/v3')},
                  'auth_url must use /v3 or /identity/v3'),
                 ({'storage_url': self.storage_url.replace(PROJECT, 'c' * 32)}, 'storage_url must end in'),
                 ({'storage_url': 'https://user' + ':pw@127.0.0.1/v1/AUTH_' + PROJECT}, 'plain https URL'),
                 ({'project_id': 'B' * 32}, 'project_id must be'),
                 ({'plain_http': []}, 'plain_http must list'),
                 ({'plain_http': ['https://127.0.0.1:1']}, 'http:// URLs'),
                 ({'plain_http': ['http://127.0.0.2:1']}, 'on the auth_url or storage_url host'),
                 ({'plain_http': ['http://127.0.0.1:80/admin']}, 'on the auth_url or storage_url host'),
                 ({'plain_http': ['http://127.0.0.1:80', 'http://127.0.0.1:80']}, 'must not repeat'),
                 ({'storage_url': self.storage_url.replace('/v1/', '/object/v1/')}, 'storage_url must end in'),
                 ({'storage_url': self.storage_url.replace('/v1/', '/swift/swift/v1/')}, 'storage_url must end in'),
                 ({'extra': 1}, 'exactly auth_url')]
        for index, (changes, message) in enumerate(cases):
            with self.subTest(message), tempfile.TemporaryDirectory() as parent:
                folder = self.deliver(Path(parent) / f'd{index}', endpoint=self.endpoint(**changes))
                with self.assertRaisesRegex(devstack.DeliveryError, message):
                    devstack.read_delivery(folder, os.getuid())

    def test_storage_url_may_use_the_devstack_swift_mount(self):
        mounted = self.storage_url.replace('/v1/', '/swift/v1/')
        devstack.check_endpoint(self.endpoint(storage_url=mounted))   # no error
        probes = ['http://127.0.0.1', 'http://127.0.0.1:80/swift/v1', f'http://127.0.0.1/swift/v1/AUTH_{PROJECT}',
                  'http://127.0.0.1:80/identity/v3']
        devstack.check_endpoint(self.endpoint(storage_url=mounted, plain_http=probes))   # no error

    def test_every_endpoint_host_needs_a_plain_http_probe(self):
        other = self.storage_url.replace('127.0.0.1', 'localhost')
        with self.assertRaisesRegex(devstack.DeliveryError, 'every host'):
            devstack.check_endpoint(self.endpoint(storage_url=other))
        devstack.check_endpoint(self.endpoint(storage_url=other,
                                              plain_http=['http://127.0.0.1:80', 'http://localhost:80']))

    def test_auth_url_may_use_the_root_v3_path_as_the_validator_does(self):
        root = self.auth_url.replace('/identity/v3', '/v3')
        devstack.check_endpoint(self.endpoint(auth_url=root))   # no error

    def test_a_network_failure_is_status_zero_without_detail(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]   # closed once the block ends
        self.assertEqual(devstack._call(f'https://127.0.0.1:{port}/v3/auth/tokens', 'GET', {},
                                        ssl.create_default_context(), timeout=2), (0, b''))

    def test_credentials_are_checked_and_never_reused_or_shown(self):
        bad = dict(self.credential('reader'), auth_url='https://127.0.0.1:1/identity/v3')
        reused = dict(self.credential('cleanup'), application_credential_id=IDS['uploader'])
        tempauth = {'auth_type': 'v1tempauth', 'auth_url': self.auth_url, 'user': 'a:b', 'key': 'k' * 20}
        shared = self.teacher(user_secret=CREDENTIAL_KEYS['reader'])
        cases = [({'reader.json': json.dumps(bad)}, 'auth_url must be the one in endpoint.json'),
                 ({'cleanup.json': json.dumps(reused)}, 'its own application credential'),
                 ({'uploader.json': json.dumps(tempauth)}, 'exactly a v3applicationcredential'),
                 ({'uploader.json': '{not json'}, 'not valid JSON'),
                 ({'ca.pem': self.ca.read_text() + '-----BEGIN ' + 'PRIVATE KEY-----\n'}, 'never a key'),
                 # The teacher logs in like a human: an application credential is refused.
                 ({'teacher.json': json.dumps(self.credential('validator'))}, 'cannot be a human teacher'),
                 ({'teacher.json': json.dumps(self.teacher(auth_type='v3applicationcredential'))},
                  'cannot be a human teacher'),
                 ({'teacher.json': json.dumps(self.teacher(user_secret='has a space in it'))}, 'unexpected shape'),
                 ({'teacher.json': json.dumps(self.teacher(user_id='D' * 32))}, 'user_id must be 32 lowercase hex'),
                 ({'teacher.json': json.dumps(self.teacher(auth_url=bad['auth_url']))}, 'teacher.json: auth_url'),
                 ({'teacher.json': json.dumps(dict(self.teacher(), domain='default'))}, 'exactly a v3password'),
                 ({'teacher.json': json.dumps(shared)}, 'no ID or secret reused')]
        for index, (files, message) in enumerate(cases):
            with self.subTest(message), tempfile.TemporaryDirectory() as parent:
                folder = self.deliver(Path(parent) / f'd{index}', **files)
                with self.assertRaisesRegex(devstack.DeliveryError, message) as caught:
                    devstack.read_delivery(folder, os.getuid())
                for secret in (*CREDENTIAL_KEYS.values(), TEACHER_KEY):
                    self.assertNotIn(secret, str(caught.exception))

    def test_the_validator_folder_holds_only_its_own_credential(self):
        with tempfile.TemporaryDirectory() as parent:
            delivery = devstack.read_delivery(self.deliver(Path(parent) / 'd'), os.getuid())
            ok = devstack.read_validator(self.deliver_validator(Path(parent) / 'v'), os.getuid(), delivery)
            self.assertEqual(ok['application_credential_id'], IDS['validator'])
            cases = [({'notes.txt': 'x'}, None, 'must hold exactly'),
                     ({}, self.credential('uploader'), 'must be its own'),
                     ({}, dict(self.credential('validator'), application_credential_secret=CREDENTIAL_KEYS['cleanup']),
                      'must be its own'),
                     ({}, dict(self.credential('validator'), auth_url='https://127.0.0.1:1/identity/v3'),
                      'auth_url must be the one in endpoint.json'),
                     ({}, self.teacher(), 'exactly a v3applicationcredential')]
            for index, (files, document, message) in enumerate(cases):
                with self.subTest(message):
                    folder = self.deliver_validator(Path(parent) / f'v{index}', document, **files)
                    with self.assertRaisesRegex(devstack.DeliveryError, message) as caught:
                        devstack.read_validator(folder, os.getuid(), delivery)
                    self.assertNotIn(CREDENTIAL_KEYS['validator'], str(caught.exception))
            folder = self.deliver_validator(Path(parent) / 'loose')
            folder.chmod(0o755)
            with self.assertRaisesRegex(devstack.DeliveryError, 'validator folder must be owned by root'):
                devstack.read_validator(folder, os.getuid(), delivery)
            folder.chmod(0o700)
            (folder / 'validator.json').chmod(0o644)
            with self.assertRaisesRegex(devstack.DeliveryError, 'mode 0400 or 0600'):
                devstack.read_validator(folder, os.getuid(), delivery)
            with self.assertRaisesRegex(devstack.DeliveryError, 'validator folder is missing'):
                devstack.read_validator(Path(parent) / 'absent', os.getuid(), delivery)


    def test_closed_unrelated_ports_cannot_satisfy_http_evidence(self):
        for port in (0, 1, closed_port(), 443, 8080, 5000):
            if port == 80:
                continue
            with self.subTest(port=port), tempfile.TemporaryDirectory() as parent:
                folder = self.deliver(Path(parent) / 'd', endpoint=self.endpoint(
                    plain_http=[f'http://127.0.0.1:{port}/identity/v3']))
                with self.assertRaisesRegex(devstack.DeliveryError, 'approved HTTP port 80'):
                    devstack.read_delivery(folder, os.getuid())
        for address in ('http://127.0.0.1/identity/v3', 'http://127.0.0.1:80/identity/v3'):
            devstack.check_endpoint(self.endpoint(plain_http=[address]))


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


class TeacherLoginTests(Base):
    def login(self, credential=None, role=TEACHER_ROLE, redactor=None):
        return swift.teacher_token(credential or self.teacher(), project_id=PROJECT, role=role,
                                   context=swift.tls_context(str(self.ca)), redactor=redactor)

    def test_the_password_login_is_scoped_with_the_module_role(self):
        redactor = swift.Redactor()
        issued = self.login(redactor=redactor)
        self.assertTrue(issued.startswith('gAAAAAteacher'))
        self.assertIn(issued, redactor.secrets)
        self.assertIn(TEACHER_KEY, json.dumps(self.teacher()))   # sanity: the fixture carries the secret...
        self.assertNotIn(TEACHER_KEY, issued)                    # ...the token does not

    def test_every_teacher_mismatch_is_refused(self):
        for fault, message in (('teacher_appcred', 'password method alone'),
                               ('teacher_appcred_section', 'password method alone'),
                               ('teacher_other_user', 'another user'),
                               ('teacher_wrong_project', "module's project"),
                               ('teacher_no_role', f'the {TEACHER_ROLE} role'),
                               ('redirect', 'redirects are refused')):
            with self.subTest(fault):
                self.cloud.faults = {fault}
                with self.assertRaisesRegex(swift.SwiftError, message):
                    self.login()

    def test_an_application_credential_or_a_wrong_secret_cannot_log_in_as_the_teacher(self):
        with self.assertRaisesRegex(swift.SwiftError, 'not a Keystone password login'):
            self.login(self.credential('validator'))
        with self.assertRaisesRegex(swift.SwiftError, 'teacher login \\(HTTP 401\\)'):
            self.login(self.teacher(user_secret='Wrong-Secret-xx'))
        with self.assertRaisesRegex(swift.SwiftError, 'must be HTTPS'):
            self.login(self.teacher(auth_url=self.auth_url.replace('https', 'http')))
        with self.assertRaisesRegex(swift.SwiftError, 'the other-role role'):
            self.login(role='other-role')


class PortZeroTests(Base):
    def test_an_explicit_port_zero_is_never_read_as_port_80(self):
        # urlsplit gives port 0 for ':0' and ':00'; 0 is falsy, so 'port or 80' would read it as 80.
        for port in ('0', '00'):
            for plain in ([f'http://127.0.0.1:{port}/identity/v3'],
                          [f'http://127.0.0.1:{port}'],
                          ['http://127.0.0.1/identity/v3', f'http://127.0.0.1:{port}/identity/v3'],
                          ['http://127.0.0.1:80', f'http://127.0.0.1:{port}']):
                with self.subTest(plain=plain), self.assertRaisesRegex(devstack.DeliveryError,
                                                                       'approved HTTP port 80'):
                    devstack.check_endpoint(self.endpoint(plain_http=plain))


class PlainHttpOutcomeTests(unittest.TestCase):
    def test_only_a_refused_connection_counts_as_refused(self):
        self.assertEqual(devstack.plain_http_refused(f'http://127.0.0.1:{closed_port()}'), 'refused')
        self.assertEqual(devstack.plain_http_refused('http://cirrus-s0219-missing.invalid:1', timeout=2),
                         'name not resolved')

    def test_a_listener_that_never_answers_is_a_timeout(self):
        with socket.socket() as silent:
            silent.bind(('127.0.0.1', 0))
            silent.listen(1)   # accepts the TCP connection, never answers
            self.assertEqual(devstack.plain_http_refused(f'http://127.0.0.1:{silent.getsockname()[1]}',
                                                         timeout=0.5), 'timeout')

    def test_a_403_is_an_answer_not_a_refusal(self):
        class Denied(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(403)
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Denied)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            self.assertEqual(devstack.plain_http_refused(f'http://127.0.0.1:{server.server_address[1]}'),
                             'answered HTTP 403')
        finally:
            server.shutdown()
            server.server_close()

    def test_each_network_failure_keeps_its_own_outcome(self):
        import urllib.error
        cases = [(urllib.error.URLError(ConnectionRefusedError()), 'refused'),
                 (ConnectionRefusedError(), 'refused'),
                 (urllib.error.URLError(socket.gaierror(-2, 'unknown name')), 'name not resolved'),
                 (urllib.error.URLError(TimeoutError()), 'timeout'),
                 (TimeoutError(), 'timeout'),
                 (urllib.error.URLError(OSError(113, 'no route to host')), 'unreachable'),
                 (urllib.error.URLError('tunnel failed'), 'unreachable'),
                 (ConnectionResetError(), 'unreachable')]
        for error, outcome in cases:
            with self.subTest(outcome=outcome, error=type(error).__name__), \
                    mock.patch.object(devstack.swift, 'no_redirect_opener') as opener:
                opener.return_value.open.side_effect = error
                self.assertEqual(devstack.plain_http_refused('http://127.0.0.1:1'), outcome)


def ambient_proxy(url):
    """The process environment with every proxy variable set to url and no proxy exemption."""
    env = {k: v for k, v in os.environ.items() if k.lower() not in ('no_proxy', 'request_method')}
    env.update(http_proxy=url, HTTP_PROXY=url, https_proxy=url, HTTPS_PROXY=url, all_proxy=url, ALL_PROXY=url)
    return mock.patch.dict(os.environ, env, clear=True)


def answering(status):
    """A plain-HTTP listener on 127.0.0.1 that answers every GET with status."""
    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class ProxyIndependenceTests(unittest.TestCase):
    """Ambient client proxy settings never decide a plain-HTTP outcome."""

    def serve(self, status):
        server = answering(status)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_address[1]}'

    def test_a_refusing_proxy_cannot_turn_an_answering_endpoint_into_refused(self):
        endpoint = self.serve(403)
        with ambient_proxy(f'http://127.0.0.1:{closed_port()}'):
            self.assertEqual(devstack.plain_http_refused(endpoint), 'answered HTTP 403')

    def test_an_answering_proxy_cannot_hide_a_refusing_endpoint(self):
        proxy = self.serve(200)
        with ambient_proxy(proxy):
            self.assertEqual(devstack.plain_http_refused(f'http://127.0.0.1:{closed_port()}'), 'refused')

    def test_the_opener_has_no_proxy_even_with_proxy_settings(self):
        import urllib.request
        with ambient_proxy(f'http://127.0.0.1:{closed_port()}'):
            for opener in (swift.no_redirect_opener(), swift.no_redirect_opener(ssl.create_default_context())):
                # The default opener registers a ProxyHandler holding the environment's proxies;
                # an empty ProxyHandler({}) handles no scheme, so none is registered.
                self.assertEqual([h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)], [])
        with ambient_proxy(f'http://127.0.0.1:{closed_port()}'):
            self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler)
                                for h in urllib.request.build_opener().handlers))


class ProxyPreflightTests(Base):
    """The HTTPS endpoint checks connect directly whatever the proxy settings say."""

    def setUp(self):
        super().setUp()
        probe = mock.patch.object(devstack, 'plain_http_refused', return_value='refused')
        self.addCleanup(probe.stop)
        probe.start()

    def test_proxy_settings_cannot_change_the_https_endpoint_checks(self):
        with tempfile.TemporaryDirectory() as parent, ambient_proxy(f'http://127.0.0.1:{closed_port()}'):
            results, problems = devstack.check_endpoints(
                devstack.read_delivery(self.deliver(Path(parent) / 'd', endpoint=self.endpoint()), os.getuid()))
        self.assertEqual(problems, [])
        self.assertEqual(results['keystone_https'], 'ok')
        self.assertEqual(results['swift_tls']['delivered_ca'], 'verified')


class PreflightTests(Base):
    def setUp(self):
        super().setUp()
        # Transport outcome classification is exercised separately against real
        # listeners; these full TLS/matrix tests must not depend on host port 80.
        probe = mock.patch.object(devstack, 'plain_http_refused', return_value='refused')
        self.addCleanup(probe.stop)
        probe.start()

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
        self.assertEqual(results['plain_http_outcomes'], ['refused'])
        self.assertEqual(results['keystone_https'], 'ok')
        self.assertEqual(results['swift_tls'], {'delivered_ca': 'verified', 'system_store_only': 'certificate refused',
                                                'wrong_name': 'certificate refused'})

    def test_plain_http_that_answers_and_http_links_fail(self):
        self.cloud.faults = {'http_links'}
        with tempfile.TemporaryDirectory() as parent, mock.patch.object(
                devstack, 'plain_http_refused', side_effect=['refused', 'answered HTTP 403']):
            _, problems = devstack.check_endpoints(self.delivery(
                parent, plain_http=['http://127.0.0.1:80', 'http://127.0.0.1:80/identity/v3']))
        self.assertTrue(any('1 of 2 plain-HTTP URLs refused' in p and 'answered HTTP 403' in p for p in problems))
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
        self.assertTrue(any('refused without the delivered CA' in p and 'out of the system trust store' in p for p in problems))
        self.assertTrue(any('outside the certificate' in p for p in problems))

    REFUSALS = {'reader write refused', 'reader delete refused', 'cleanup write refused',
                'uploader other container refused', 'reader other container refused',
                'cleanup other container refused', 'uploader delete refused'}

    def test_access_rules_pass_and_every_refusal_has_a_passing_control(self):
        before = len(self.cloud.tokens)
        statuses, controls, gaps, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r1')
        self.assertEqual((problems, gaps), ([], []))
        self.assertEqual(statuses['anonymous read refused'], 401)
        self.assertEqual(statuses['uploader delete refused'], 401)
        self.assertEqual(controls, dict.fromkeys(self.REFUSALS, 200))   # status codes only, no cause named
        self.assertEqual(len(self.cloud.tokens) - before, 3)   # one login per role, none during the matrix
        self.assertEqual(self.cloud.objects, {})

    def test_a_403_refusal_is_accepted_with_its_control(self):
        self.cloud.faults = {'acl_403'}
        statuses, controls, gaps, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r1b')
        self.assertEqual((problems, gaps), ([], []))
        self.assertEqual(statuses['reader write refused'], 403)
        self.assertEqual(controls, dict.fromkeys(self.REFUSALS, 200))

    def test_an_expired_token_fails_the_matrix_instead_of_looking_refused(self):
        self.cloud.faults = {'expire_reader'}
        before = len(self.cloud.tokens)
        statuses, controls, _, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r1c')
        self.assertEqual(statuses['reader reads'], 200)
        self.assertEqual(statuses['reader write refused'], 401)   # looks refused...
        self.assertEqual(controls['reader write refused'], 401)   # ...but the token is dead
        for step in ('reader write refused', 'reader delete refused', 'reader other container refused'):
            self.assertTrue(any(f'{step}: refused (HTTP 401), but the same token' in p for p in problems), problems)
        self.assertEqual(len(self.cloud.tokens) - before, 3)   # no new login hid the expiry
        self.assertEqual(controls['uploader delete refused'], 200)

    def test_a_token_storage_never_accepts_fails_the_matrix(self):
        self.cloud.faults = {'reject_cleanup'}
        _, controls, _, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r1d')
        self.assertEqual(controls['cleanup write refused'], 401)
        self.assertTrue(any('cleanup write refused: refused (HTTP 401), but the same token was then refused '
                            'an allowed HEAD' in p for p in problems), problems)

    def test_with_access_rules_an_uploader_delete_fails(self):
        self.cloud.faults = {'uploader_delete'}
        _, _, gaps, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r2')
        self.assertEqual(gaps, [])
        self.assertTrue(any('uploader delete refused: HTTP 204' in p for p in problems), problems)

    def test_acl_only_records_the_two_known_gaps(self):
        self.cloud.faults = {'acl'}
        statuses, _, gaps, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r2b', 'acl')
        self.assertEqual(problems, [])
        self.assertEqual(len(gaps), 2)
        self.assertTrue(gaps[0].startswith('cleanup write refused: allowed (HTTP 201)'))
        self.assertTrue(gaps[1].startswith('uploader delete refused: allowed (HTTP 204)'))
        self.assertEqual(statuses['cleanup deletes'], 404)
        self.assertEqual(self.cloud.objects, {})   # the cleanup PUT's object is removed too
        with self.assertRaises(ValueError):
            devstack.run_matrix(self.clients(), CONTAINER, 'r2c', 'none')

    def test_acl_gaps_fail_when_access_rules_are_expected(self):
        self.cloud.faults = {'acl'}
        _, _, gaps, problems = devstack.run_matrix(self.clients(), CONTAINER, 'r2d')
        self.assertEqual(gaps, [])
        self.assertTrue(any('cleanup write refused: HTTP 201' in p for p in problems), problems)

    def test_too_much_access_fails_the_matrix(self):
        for fault, step in (('reader_writes', 'reader write refused'), ('altered_read', 'different bytes'),
                            ('account_wide', 'reader other container refused')):
            with self.subTest(fault):
                self.cloud.faults, self.cloud.objects = {fault}, {}
                _, _, _, problems = devstack.run_matrix(self.clients(), CONTAINER, f'r-{fault}')
                self.assertTrue(any(step in p for p in problems), problems)

    def preflight(self, parent, record, cleanup, run_id, redact=None, enforcement='access_rules', delivery=None):
        config = {'storage': {'container': CONTAINER, 'roles': ROLES, 'enforcement': enforcement}, **MODULE_SCOPE}
        return checkpoint.devstack_preflight(delivery or self.delivery(parent), config, record, cleanup, run_id,
                                             redact or swift.Redactor(), lambda line: None,
                                             validator=self.credential('validator'))

    def test_the_runner_preflight_end_to_end(self):
        record, redact = {'problems': []}, swift.Redactor()
        cleanup = checkpoint.Cleanup({}, redact)
        with tempfile.TemporaryDirectory() as parent:
            delivery = self.delivery(parent)
            for value in (*delivery.secrets(), CREDENTIAL_KEYS['validator']):
                redact.add(value)
            clients, bearer, project = self.preflight(parent, record, cleanup, 'r3', redact, delivery=delivery)
        self.assertEqual(project, PROJECT)
        self.assertTrue(bearer.startswith('gAAAAAteacher'))   # the password login, not an application credential
        self.assertEqual(record['preflight']['teacher'], 'ok')
        self.assertEqual(record['preflight']['validator'], {'token': 'ok', 'validates_teacher': 200,
                                                            'swift_refused': 403, 'user_list_refused': 403,
                                                            'teacher_swift_refused': 403, 'group_grants': 'ok'})
        self.assertEqual(record['preflight']['tokens'], 'ok')
        self.assertEqual(record['preflight']['known_gaps'], [])
        self.assertEqual(record['preflight']['enforcement'], 'access_rules')
        self.assertEqual(record['preflight']['controls'], dict.fromkeys(self.REFUSALS, 200))
        self.assertNotIn('refused_by', record['preflight'])
        self.assertEqual(set(clients), set(ROLES))
        self.assertEqual(cleanup.run(), [])
        self.assertEqual(cleanup.results['preflight_objects'], 'ok')
        self.assertFalse(redact.leaks(json.dumps(record)))

    def test_the_teacher_and_the_validation_credential_must_pass_before_the_run(self):
        cases = [('teacher_swift', 'validation credential failed', 'teacher must have no Swift'),
                 ('groups_forbidden', 'validation credential failed', 'grant reads failed'),
                 ('roles_forbidden', 'validation credential failed', 'grant reads failed'),
                 ('missing_membership', 'validation credential failed', 'grant reads failed'),
                 ('missing_assignment', 'validation credential failed', 'grant reads failed'),
                 ('teacher_appcred', 'the teacher login failed', 'teacher login: the teacher token was not issued '
                                                                  'for the password method alone'),
                 ('teacher_no_role', 'the teacher login failed', f'the {TEACHER_ROLE} role'),
                 ('validate_forbidden', 'validation credential failed', 'identity:validate_token'),
                 ('validator_swift', 'validation credential failed', 'swift refused expected 401 or 403, got HTTP 200'),
                 ('validator_lists_users', 'validation credential failed', 'user list refused expected 401 or 403')]
        for fault, stop, problem in cases:
            with self.subTest(fault), tempfile.TemporaryDirectory() as parent:
                self.cloud.faults, self.cloud.objects = {fault}, {}
                record, cleanup = {'problems': []}, checkpoint.Cleanup({}, swift.Redactor())
                with self.assertRaisesRegex(RuntimeError, stop):
                    try:
                        self.preflight(parent, record, cleanup, f'r7{fault}')
                    finally:
                        self.assertEqual(cleanup.run(), [])
                self.assertTrue(any(problem in p for p in record['problems']), record['problems'])
                self.assertEqual(self.cloud.objects, {})   # the preflight objects are removed either way

    def test_a_validator_token_with_another_role_fails(self):
        record = {'problems': []}
        with tempfile.TemporaryDirectory() as parent:
            delivery = self.delivery(parent)
            bearer = swift.teacher_token(self.teacher(), project_id=PROJECT, role=TEACHER_ROLE,
                                         context=swift.tls_context(str(self.ca)))
            self.cloud.faults = {'extra_role'}
            results, problems = devstack.check_validator(delivery, self.credential('validator'), SERVICE_PROJECT,
                                                         bearer, swift.Redactor())
            self.assertEqual(results, {'token': 'FAILED'})
            self.assertTrue(any('exactly the service role' in p for p in problems), problems)
            self.cloud.faults = set()
            _, problems = devstack.check_validator(delivery, self.credential('validator'), 'c' * 32, bearer,
                                                   swift.Redactor())
            self.assertTrue(any('expected project' in p for p in problems), problems)
            _, problems = devstack.check_validator(delivery, self.credential('validator'), SERVICE_PROJECT,
                                                   'gAAAAAnot-a-teacher', swift.Redactor())
            self.assertTrue(any('did not validate the teacher token (HTTP 404)' in p for p in problems), problems)
        self.assertEqual(record['problems'], [])

    def test_an_expired_token_fails_the_runner_preflight(self):
        self.cloud.faults = {'expire_reader'}
        record, redact = {'problems': []}, swift.Redactor()
        cleanup = checkpoint.Cleanup({}, redact)
        with tempfile.TemporaryDirectory() as parent, self.assertRaisesRegex(RuntimeError, 'access matrix failed'):
            try:
                self.preflight(parent, record, cleanup, 'r3x', redact)
            finally:
                self.assertEqual(cleanup.run(), [])
        self.assertEqual(record['preflight']['access_matrix']['reader write refused'], 401)
        self.assertEqual(record['preflight']['controls']['reader write refused'], 401)
        self.assertTrue(any('the refusal is not evidence' in p for p in record['problems']))
        self.assertEqual(self.cloud.objects, {})

    def test_the_runner_passes_its_enforcement_and_records_the_gaps(self):
        self.cloud.faults = {'acl'}
        for enforcement in ('acl', 'access_rules'):
            with self.subTest(enforcement), tempfile.TemporaryDirectory() as parent:
                record, cleanup = {'problems': []}, checkpoint.Cleanup({}, swift.Redactor())
                try:
                    self.preflight(parent, record, cleanup, f'r6{enforcement}', enforcement=enforcement)
                except RuntimeError:
                    self.assertEqual(enforcement, 'access_rules')   # ACL-only gaps fail the evidence setting
                    self.assertTrue(any('cleanup write refused' in p for p in record['problems']))
                else:
                    self.assertEqual(enforcement, 'acl')
                    self.assertEqual(len(record['preflight']['known_gaps']), 2)
                finally:
                    cleanup.run()
        self.assertEqual(self.cloud.objects, {})

    def test_a_preflight_object_left_behind_fails_the_cleanup(self):
        record, redact = {'problems': []}, swift.Redactor()
        cleanup = checkpoint.Cleanup({}, redact)
        with tempfile.TemporaryDirectory() as parent:
            self.preflight(parent, record, cleanup, 'r5', redact)
        self.cloud.objects['s0219-preflight-r5-a'] = b'left'
        self.cloud.faults = {'delete_noop'}   # Swift says 204 but the object stays
        self.assertTrue(cleanup.run())
        self.assertNotEqual(cleanup.results['preflight_objects'], 'ok')

    def test_a_failed_matrix_stops_the_run_before_anything_starts(self):
        self.cloud.faults = {'reader_writes'}
        record = {'problems': []}
        cleanup = checkpoint.Cleanup({}, swift.Redactor())
        with tempfile.TemporaryDirectory() as parent, self.assertRaisesRegex(RuntimeError, 'access matrix failed'):
            self.preflight(parent, record, cleanup, 'r4')
        self.assertTrue(record['problems'])
        cleanup.run()
        self.assertEqual(self.cloud.objects, {})   # the probe object the reader wrote is removed too


class SwiftMountPreflightTests(PreflightTests):
    """Every preflight test again, with the storage URL under DevStack's Apache /swift mount."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.storage_url = cls.storage_url.replace('/v1/', '/swift/v1/')


class DevstackConfigTests(unittest.TestCase):
    def config(self, **env):
        """The committed config with its two placeholders replaced by reviewed-looking values."""
        config = json.loads((ROOT / 'tests/integration/checkpoint1.devstack.json').read_text())
        config.update(json.loads(json.dumps(MODULE_SCOPE)))
        config['services'][0]['env'].update(env)
        return config

    def load(self, config):
        with tempfile.NamedTemporaryFile('w', suffix='.json') as handle:
            json.dump(config, handle)
            handle.flush()
            return checkpoint.load_config(handle.name)

    def test_the_committed_config_waits_for_the_reviewed_values(self):
        with self.assertRaisesRegex(checkpoint.ConfigError, 'still hold REPLACE_WITH placeholders'):
            checkpoint.load_config(ROOT / 'tests/integration/checkpoint1.devstack.json')
        loaded = self.load(self.config())
        self.assertTrue(loaded['evidence'])
        self.assertEqual(loaded['keystone_validator']['factory'], 'services.auth.keystone:live_attendance_validator')
        self.assertNotIn('CIRRUS_ATTENDANCE_AUTH_FACTORY', loaded['services'][0]['env'])   # the runner sets it

    def test_rehearsal_settings_are_refused(self):
        for env in ({'CIRRUS_SAIO_REHEARSAL': '1'},
                    {'CIRRUS_ATTENDANCE_AUTH_FACTORY': 'tests.integration.checkpoint1_identity:build'}):
            with self.subTest(env), self.assertRaisesRegex(checkpoint.ConfigError, 'rehearsal-only'):
                self.load(self.config(**env))
        config = self.config()
        config['keystone_validator']['factory'] = 'tests.integration.checkpoint1_identity:build'
        with self.assertRaisesRegex(checkpoint.ConfigError, 'for the SAIO rehearsal only'):
            self.load(config)

    def test_the_runner_owns_the_uploader_keystone_settings(self):
        for name in checkpoint.RUNNER_OWNED_ENV:
            with self.subTest(name), self.assertRaisesRegex(checkpoint.ConfigError, f'the runner sets {name}'):
                self.load(self.config(**{name: 'x'}))

    def test_the_teacher_and_validator_blocks_are_checked(self):
        cases = [(('teacher', 'module_id'), 'other-module', '"teacher" must be'),
                 (('teacher', 'role'), 'member', '"teacher" must be'),
                 (('teacher', 'role'), 'REPLACE_WITH_TEACHER_MODULE_ROLE', 'REPLACE_WITH placeholders'),
                 (('keystone_validator', 'factory'), 'no-colon', '"keystone_validator" must be'),
                 (('keystone_validator', 'factory'), 'example.fake:build', 'must use'),
                 (('keystone_validator', 'factory'), 'services.auth.keystone:attendance_validator', 'must use'),
                 (('keystone_validator', 'factory'), 'services.auth.keystone:other_validator', 'must use'),
                 (('keystone_validator', 'service_project_id'), 'E' * 32, '"keystone_validator" must be')]
        for (block, key), value, message in cases:
            with self.subTest(f'{block}.{key}={value}'):
                config = self.config()
                config[block][key] = value
                with self.assertRaisesRegex(checkpoint.ConfigError, message):
                    self.load(config)
        config = self.config()
        del config['teacher']
        with self.assertRaisesRegex(checkpoint.ConfigError, '"teacher" must be'):
            self.load(config)
        saio = json.loads((ROOT / 'tests/integration/checkpoint1.saio-real.json').read_text())
        saio['teacher'] = MODULE_SCOPE['teacher']
        with self.assertRaisesRegex(checkpoint.ConfigError, 'belong to a DevStack run only'):
            self.load(saio)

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

    def test_enforcement_is_required_and_evidence_needs_access_rules(self):
        config = self.config()
        del config['storage']['enforcement']
        with self.assertRaisesRegex(checkpoint.ConfigError, 'needs "enforcement"'):
            self.load(config)
        config = self.config()
        config['storage']['enforcement'] = 'acl'
        with self.assertRaisesRegex(checkpoint.ConfigError, 'evidence run needs "enforcement": "access_rules"'):
            self.load(config)
        config['evidence'] = False
        self.assertEqual(self.load(config)['storage']['enforcement'], 'acl')

    def test_a_devstack_run_needs_both_delivered_folders(self):
        with self.assertRaisesRegex(checkpoint.ConfigError, '--credentials DIR'):
            checkpoint.run(self.load(self.config()), kafka=None, record_path=Path('/nonexistent/r.json'))
        with self.assertRaisesRegex(checkpoint.ConfigError, '--validator DIR'):
            checkpoint.run(self.load(self.config()), kafka=None, record_path=Path('/nonexistent/r.json'),
                           credentials_dir=Path('/nonexistent/c'))


class UploaderKeystoneTests(Base):
    def test_the_module_map_has_the_shape_of_the_validator_module_mapping(self):
        # services.auth.keystone.ModuleMapping (#168): project_id and required_role.
        self.assertEqual(checkpoint.module_scopes(MODULE_SCOPE, PROJECT),
                         {'synthetic-module': {'project_id': PROJECT, 'required_role': TEACHER_ROLE}})

    def test_only_the_uploader_gets_the_validator_files_and_settings(self):
        keystone = {'factory': MODULE_SCOPE['keystone_validator']['factory'], 'service_project_id': SERVICE_PROJECT,
                    'credential': self.credential('validator'),
                    'module_scopes': {'synthetic-module': {'project_id': PROJECT, 'required_role': TEACHER_ROLE}}}
        services = [{'name': 'uploader', 'swift_identity': 'uploader'}, {'name': 'worker', 'swift_identity': 'reader'}]
        uid = os.getuid()
        with tempfile.TemporaryDirectory() as parent:
            prepared = checkpoint.prepare_services(
                Path(parent), services, {'uploader': uid, 'worker': uid}, None, self.auth_url, str(self.ca),
                credentials={role: self.credential(role) for role in ROLES}, keystone=keystone)
            uploader, worker = prepared['uploader']['env'], prepared['worker']['env']
            self.assertEqual(uploader['CIRRUS_ATTENDANCE_AUTH_FACTORY'], 'services.auth.keystone:live_attendance_validator')
            self.assertEqual(uploader['CIRRUS_KEYSTONE_SERVICE_PROJECT_ID'], SERVICE_PROJECT)
            self.assertEqual(uploader['CIRRUS_KEYSTONE_CA_FILE'], uploader['CIRRUS_SWIFT_CA_FILE'])
            for name in ('CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'):
                path = Path(uploader[name])
                self.assertEqual(path.parent, prepared['uploader']['home'])
                self.assertEqual(path.stat().st_mode & 0o777, 0o400)
                self.assertEqual(path.stat().st_nlink, 1)
            self.assertEqual(json.loads(Path(uploader['CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE']).read_text()),
                             self.credential('validator'))
            self.assertEqual(json.loads(Path(uploader['CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE']).read_text()),
                             {'synthetic-module': {'project_id': PROJECT, 'required_role': TEACHER_ROLE}})
            self.assertFalse([name for name in worker if name in checkpoint.RUNNER_OWNED_ENV])
            self.assertNotIn(CREDENTIAL_KEYS['validator'],
                             ''.join(p.read_text() for p in prepared['worker']['home'].iterdir() if p.is_file()))


if __name__ == '__main__':
    unittest.main()
