"""S03-17 TLS in transit, offline: certificate generation, client and server helpers, the case
table and the endpoint configurations, with local servers on 127.0.0.1 (no Docker, no network).

The same probes run against the real Kafka, PostgreSQL and HTTPS endpoints in `make tls-check`.
Tests that need certificates generate them with scripts/tls/make-test-ca.sh, which needs the
OpenSSL 3 command line (present in the pinned Python image and on the CI runner).
"""
import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TLS = ROOT / 'scripts/tls'
sys.path.insert(0, str(TLS))
import impostor  # noqa: E402
import kafka_client_probe  # noqa: E402
import sample_https_server  # noqa: E402
import tls_check  # noqa: E402
import tls_probe  # noqa: E402

GENERATOR = TLS / 'make-test-ca.sh'
SERVICE = 'svc.cirrus.test'
ALT = 'alt.cirrus.test'
IMPOSTOR = 'impostor.cirrus.test'
MISMATCH = 'svc.other.test'
CERTS = {}


def openssl3():
    if not shutil.which('openssl'):
        return False
    return subprocess.run(['openssl', 'version'], capture_output=True, text=True).stdout.startswith('OpenSSL 3')


def generate(out, *specs):
    return subprocess.run(['sh', str(GENERATOR), str(out), *specs], capture_output=True, text=True)


def setUpModule():
    if not openssl3():
        return
    CERTS['dir'] = tempfile.mkdtemp(prefix='cirrus-tls-test-')
    result = generate(CERTS['dir'], f'svc={SERVICE},{ALT}', f'rogue-impostor={IMPOSTOR}')
    if result.returncode:
        raise RuntimeError(result.stderr)


def tearDownModule():
    if 'dir' in CERTS:
        shutil.rmtree(CERTS['dir'])


def cert(name):
    return str(Path(CERTS['dir']) / name)


def needs_certs(test):
    return unittest.skipUnless(openssl3(), 'needs the OpenSSL 3 command line')(test)


def x509_text(path, *options):
    return subprocess.run(['openssl', 'x509', '-in', path, '-noout', *options], capture_output=True,
                          text=True, check=True).stdout


@needs_certs
class GeneratorTest(unittest.TestCase):
    def test_files_and_modes(self):
        names = sorted(os.listdir(CERTS['dir']))
        self.assertEqual(names, ['ca.pem', 'rogue-ca.pem', 'rogue-impostor.key', 'rogue-impostor.pem',
                                 'svc.key', 'svc.pem'])  # no CA key, CSR or extension file left
        for key in ('svc.key', 'rogue-impostor.key'):
            self.assertEqual(os.stat(cert(key)).st_mode & 0o777, 0o600)

    def test_chains(self):
        def verify(ca, leaf):
            return subprocess.run(['openssl', 'verify', '-x509_strict', '-purpose', 'sslserver', '-CAfile',
                                   cert(ca), cert(leaf)], capture_output=True).returncode
        self.assertEqual(verify('ca.pem', 'svc.pem'), 0)
        self.assertNotEqual(verify('rogue-ca.pem', 'svc.pem'), 0)
        self.assertEqual(verify('rogue-ca.pem', 'rogue-impostor.pem'), 0)
        self.assertNotEqual(verify('ca.pem', 'rogue-impostor.pem'), 0)

    def test_server_certificate_extensions(self):
        text = x509_text(cert('svc.pem'), '-ext', 'subjectAltName,basicConstraints,extendedKeyUsage,keyUsage')
        self.assertEqual(re.findall(r'DNS:([\w.-]+)', text), [SERVICE, ALT])  # exactly these names
        self.assertIn('CA:FALSE', text)
        self.assertIn('TLS Web Server Authentication', text)
        self.assertNotIn('Client Authentication', text)
        self.assertIn('Digital Signature', text)
        self.assertNotIn('Certificate Sign', text)

    def test_ca_and_lifetime(self):
        ca = x509_text(cert('ca.pem'), '-ext', 'basicConstraints,keyUsage')
        self.assertIn('CA:TRUE, pathlen:0', ca)
        self.assertIn('Certificate Sign', ca)
        for name, days in (('ca.pem', 2), ('svc.pem', 1)):
            seconds = 86400 * days
            self.assertEqual(subprocess.run(['openssl', 'x509', '-in', cert(name), '-noout', '-checkend',
                                             str(seconds - 60)], capture_output=True).returncode, 0)
            self.assertNotEqual(subprocess.run(['openssl', 'x509', '-in', cert(name), '-noout', '-checkend',
                                                str(seconds + 60)], capture_output=True).returncode, 0)

    def test_key_is_p256(self):
        text = subprocess.run(['openssl', 'pkey', '-in', cert('svc.key'), '-noout', '-text'],
                              capture_output=True, text=True, check=True).stdout
        self.assertIn('prime256v1', text)
        self.assertIn('ecdsa-with-SHA256', x509_text(cert('svc.pem'), '-text'))

    def test_two_runs_have_different_cas(self):
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(generate(other, f'svc={SERVICE}').returncode, 0)
            self.assertNotEqual(Path(other, 'ca.pem').read_bytes(), Path(cert('ca.pem')).read_bytes())

    def test_tar_mode_writes_only_to_stdout(self):
        result = subprocess.run(['sh', str(GENERATOR), '--tar', f'svc={SERVICE}'], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with tarfile.open(fileobj=io.BytesIO(result.stdout)) as tar:
            names = sorted(Path(m.name).name for m in tar.getmembers() if m.isfile())
        self.assertEqual(names, ['ca.pem', 'rogue-ca.pem', 'svc.key', 'svc.pem'])

    def test_refuses_bad_input(self):
        with tempfile.TemporaryDirectory() as out:
            for specs in ([f'svc={SERVICE},bad_name'], ['svc='], ['Bad=x.test'], ['ca=x.test'], ['svc']):
                with self.subTest(specs=specs):
                    self.assertEqual(generate(out, *specs).returncode, 2)
                    self.assertEqual(os.listdir(out), [])
            Path(out, 'existing').write_text('x')
            self.assertEqual(generate(out, f'svc={SERVICE}').returncode, 2)  # never writes into a used dir


# --- local servers -----------------------------------------------------------------------

class Quiet:
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass  # a client that rejects the certificate aborts the handshake; that is expected


class StubServer(Quiet, socketserver.ThreadingTCPServer):
    def __init__(self, handler, context=None):
        super().__init__(('127.0.0.1', 0), handler)
        self.context = context


class KafkaStub(socketserver.BaseRequestHandler):
    """Answers ApiVersions over TLS, like a broker with only an SSL listener."""
    def handle(self):
        with self.server.context.wrap_socket(self.request, server_side=True) as sock:
            size = struct.unpack('!i', tls_probe.recv_exact(sock, 4))[0]
            body = tls_probe.recv_exact(sock, size)
            response = struct.pack('!ihi', struct.unpack('!i', body[4:8])[0], 0, 0)
            sock.sendall(struct.pack('!i', len(response)) + response)


class PostgresStub(socketserver.BaseRequestHandler):
    """TLS after SSLRequest; a plaintext StartupMessage gets the hostnossl reject error."""
    def handle(self):
        sock = self.request
        length, code = struct.unpack('!ii', tls_probe.recv_exact(sock, 8))
        if code == tls_probe.PG_SSL_REQUEST and self.server.context is None:
            sock.sendall(b'N')  # no TLS on offer: the client must give up, not fall back
            return
        if code == tls_probe.PG_SSL_REQUEST:
            sock.sendall(b'S')
            with self.server.context.wrap_socket(sock, server_side=True) as tls:
                length, code = struct.unpack('!ii', tls_probe.recv_exact(tls, 8))
                tls_probe.recv_exact(tls, length - 8)
                tls.sendall(b'R' + struct.pack('!ii', 8, 0))
            return
        tls_probe.recv_exact(sock, length - 8)
        if self.server.context is None:  # a server that accepts plaintext
            sock.sendall(b'R' + struct.pack('!ii', 8, 0))
            return
        fields = b'SFATAL\0C28000\0Mpg_hba.conf rejects connection, no encryption\0\0'
        sock.sendall(b'E' + struct.pack('!i', 4 + len(fields)) + fields)


class PlainHTTP(Quiet, socketserver.ThreadingTCPServer):
    def __init__(self):
        super().__init__(('127.0.0.1', 0), sample_https_server.Handler)


class PlainHTTPStatus(Quiet, socketserver.ThreadingTCPServer):
    """A plaintext listener that answers every request with one fixed error status."""
    def __init__(self, status):
        class Handler(sample_https_server.Handler):
            def do_GET(self):
                self.send_response(status)
                self.send_header('Content-Length', '0')
                self.end_headers()
        super().__init__(('127.0.0.1', 0), Handler)


class FragmentedHTTP(Quiet, socketserver.ThreadingTCPServer):
    """A plaintext listener that writes its response in pieces, 100 ms apart, as TCP may
    deliver it. With close_after, it hangs up after that many pieces."""
    def __init__(self, pieces, close_after=None):
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.recv(4096)
                for n, piece in enumerate(pieces):
                    if close_after is not None and n == close_after:
                        return
                    self.request.sendall(piece)
                    time.sleep(0.1)
        super().__init__(('127.0.0.1', 0), Handler)


def start(server, stack):
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    return server.server_address[1]


REAL_CONNECT = socket.create_connection


def loopback(address, timeout=None, *args, **kwargs):
    """Every test hostname resolves to 127.0.0.1, like the aliases on the tls-check network."""
    return REAL_CONNECT(('127.0.0.1', address[1]), timeout, *args, **kwargs)


@needs_certs
class ProbeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stack = stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(tls_probe.socket, 'create_connection', loopback))
        server_tls = tls_probe.server_context(cert('svc.pem'), cert('svc.key'))
        rogue_tls = tls_probe.server_context(cert('rogue-impostor.pem'), cert('rogue-impostor.key'))
        upstream_tls = tls_probe.client_context(cert('ca.pem'))
        cls.ports = {
            'http': start(sample_https_server.serve(0, cert('svc.pem'), cert('svc.key'), host='127.0.0.1'), stack),
            'kafka': start(StubServer(KafkaStub, server_tls), stack),
            'postgres': start(StubServer(PostgresStub, server_tls), stack),
        }
        cls.impostor = {protocol: start(impostor.serve(0, protocol, (SERVICE, port), rogue_tls, upstream_tls,
                                                        host='127.0.0.1'), stack)
                         for protocol, port in cls.ports.items()}
        cls.plain_http = start(PlainHTTP(), stack)
        cls.plain_http_errors = {status: start(PlainHTTPStatus(status), stack) for status in (401, 404, 500)}
        cls.plain_postgres = start(StubServer(PostgresStub, None), stack)
        cls.fragmented = {
            '200': start(FragmentedHTTP([b'HTTP/1.1 ', b'200 OK\r\nContent-Length: 0\r\n\r\n']), stack),
            '404': start(FragmentedHTTP([b'HTTP/1.1 4', b'04 Not', b' Found\r\nContent-Length: 0\r\n\r\n']), stack),
            'byte-by-byte': start(FragmentedHTTP([bytes([b]) for b in b'HTTP/1.1 200 OK\r\n\r\n']), stack),
            'cut-off': start(FragmentedHTTP([b'HTTP/1.1 ', b'200 OK\r\n'], close_after=1), stack),
        }

    @classmethod
    def tearDownClass(cls):
        cls.stack.close()

    def spec(self, closed=None):
        return {'cafile': cert('ca.pem'), 'endpoints': [
            {'name': protocol, 'protocol': protocol, 'host': SERVICE, 'port': port, 'mismatch_host': MISMATCH,
             'impostor': [IMPOSTOR, self.impostor[protocol]], 'closed_ports': (closed or {}).get(protocol, [])}
            for protocol, port in self.ports.items()]}

    def run_cases(self, spec):
        out = io.StringIO()
        failures = tls_probe.run_cases(spec, out=out)
        return failures, out.getvalue()

    def test_every_case_passes_with_the_verifying_client(self):
        failures, out = self.run_cases(self.spec())
        self.assertEqual(failures, [], out)
        self.assertEqual(out.count(' got='), 15)
        self.assertIn('case=trusted expected=ok got=ok detail="TLSv1.3', out)
        self.assertIn('HTTP/1.0 200 OK', out)
        self.assertIn('Kafka ApiVersions ok', out)
        self.assertIn('PostgreSQL asked for authentication', out)
        self.assertIn('no encryption', out)

    def test_mutation_client_without_verification_is_caught(self):
        """If client_context stopped verifying (the classic CERT_NONE 'fix'), the check fails."""
        with mock.patch.object(tls_probe, 'client_context', lambda cafile: tls_probe.unverified_context()):
            failures, out = self.run_cases(self.spec())
        failed = sorted({f.split(':')[0] for f in failures})
        self.assertEqual(failed, sorted(f'{p}/{c}' for p in self.ports for c in ('untrusted-ca', 'hostname-mismatch')))

    def test_mutation_client_without_hostname_check_is_caught(self):
        def no_hostname(cafile):
            context = ssl.create_default_context(cafile=cafile)
            context.check_hostname = False
            return context
        with mock.patch.object(tls_probe, 'client_context', no_hostname):
            failures, _ = self.run_cases(self.spec())
        self.assertEqual(sorted(f.split(':')[0] for f in failures),
                         sorted(f'{p}/hostname-mismatch' for p in self.ports))

    def test_mutation_client_trusting_system_cas_only_is_caught(self):
        with mock.patch.object(tls_probe, 'client_context', lambda cafile: ssl.create_default_context()):
            failures, _ = self.run_cases(self.spec())
        self.assertTrue(all('/trusted: expected ok, got untrusted' in f for f in failures if '/trusted' in f))
        self.assertEqual(len([f for f in failures if '/trusted:' in f]), 3)

    def test_plaintext_listener_is_caught(self):
        failures, out = self.run_cases(self.spec(closed={'http': [self.plain_http],
                                                         'postgres': [self.plain_postgres]}))
        self.assertEqual(sorted(f.split(':')[0] for f in failures),
                         [f'http/port-{self.plain_http}-closed', f'postgres/port-{self.plain_postgres}-closed'])
        self.assertIn('got=served', out)

    def test_plaintext_http_error_status_is_served(self):
        """Review on #119: a plaintext listener answering 4xx/5xx still serves plaintext HTTP."""
        for status, port in self.plain_http_errors.items():
            with self.subTest(status=status):
                got, detail = tls_probe.probe_plain(SERVICE, port, 'http')
                self.assertEqual(got, 'served', detail)
                self.assertIn(f' {status} ', detail)
        failures, _ = self.run_cases(self.spec(closed={'http': list(self.plain_http_errors.values())}))
        self.assertEqual(sorted(f.split(':')[0] for f in failures),
                         sorted(f'http/port-{port}-closed' for port in self.plain_http_errors.values()))

    def test_fragmented_plaintext_http_is_served(self):
        """Review on #119: TCP may split the status line; a partial read is not a refusal."""
        for name, port in self.fragmented.items():
            with self.subTest(name=name):
                got, detail = tls_probe.probe_plain(SERVICE, port, 'http')
                self.assertEqual(got, 'served', detail)
        self.assertIn(' 404 ', tls_probe.probe_plain(SERVICE, self.fragmented['404'], 'http')[1])
        failures, _ = self.run_cases(self.spec(closed={'http': list(self.fragmented.values())}))
        self.assertEqual(sorted(f.split(':')[0] for f in failures),
                         sorted(f'http/port-{port}-closed' for port in self.fragmented.values()))

    def test_status_line_reader_is_bounded(self):
        class Endless:
            def __init__(self): self.reads = 0
            def gettimeout(self): return 2.0
            def settimeout(self, value): pass
            def sendall(self, data): pass
            def recv(self, size):
                self.reads += 1
                return b'x' * min(size, 100)  # never a CRLF
        sock = Endless()
        with self.assertRaises(tls_probe.ProtocolError):
            tls_probe.http_talk(sock, SERVICE)
        self.assertLessEqual(sock.reads, -(-tls_probe.STATUS_LINE_LIMIT // 100))  # ceil

    def test_plaintext_postgres_server_is_served_not_refused(self):
        self.assertEqual(tls_probe.probe_plain(SERVICE, self.plain_postgres, 'postgres')[0], 'served')
        self.assertEqual(tls_probe.probe_plain(SERVICE, self.plain_http, 'http')[0], 'served')

    def test_postgres_server_declining_tls_is_refused(self):
        self.assertEqual(tls_probe.probe_tls(SERVICE, self.plain_postgres, tls_probe.client_context(cert('ca.pem')),
                                             'postgres')[0], 'refused')

    def test_tls_client_against_plaintext_server_is_not_ok(self):
        got, _ = tls_probe.probe_tls(SERVICE, self.plain_http, tls_probe.client_context(cert('ca.pem')), 'http')
        self.assertEqual(got, 'refused')

    def test_servers_require_tls_1_2(self):
        context = tls_probe.server_context(cert('svc.pem'), cert('svc.key'))
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        got, detail = tls_probe.probe_tls(SERVICE, self.ports['http'], tls_probe.client_context(cert('ca.pem')), 'http')
        self.assertTrue(detail.startswith('TLSv1.3 '), detail)

    def test_unreachable_is_not_refused(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]  # bound, never listening: connection refused
            self.assertEqual(tls_probe.probe_plain(SERVICE, port, 'http')[0], 'unreachable')
            self.assertEqual(tls_probe.probe_tls(SERVICE, port, tls_probe.client_context(cert('ca.pem')),
                                                 'kafka')[0], 'unreachable')

    def test_wait_ready(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tls_probe.wait_ready(self.spec(), timeout=10)
        self.assertEqual(out.getvalue().count('ready endpoint='), 3)


class ContextTest(unittest.TestCase):
    def test_client_context_is_strict(self):
        context = tls_probe.client_context(None)
        self.assertEqual(tls_probe.context_problems(context), [])
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    @needs_certs
    def test_client_context_trusts_only_the_given_ca(self):
        context = tls_probe.client_context(cert('ca.pem'))
        self.assertEqual(len(context.get_ca_certs()), 1)

    def test_context_problems_name_each_weakness(self):
        self.assertEqual(tls_probe.context_problems(tls_probe.unverified_context()),
                         ['certificate verification is off', 'hostname checking is off'])
        old = tls_probe.client_context(None)
        old.minimum_version = ssl.TLSVersion.TLSv1
        self.assertEqual(tls_probe.context_problems(old), ['minimum version TLSv1 is below TLS 1.2'])
        # A bare context takes the platform's default floor, which may be MINIMUM_SUPPORTED.
        bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        bare.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        self.assertEqual(tls_probe.context_problems(bare), ['minimum version MINIMUM_SUPPORTED is below TLS 1.2'])

    def test_classify(self):
        def verify_error(code):
            error = ssl.SSLCertVerificationError('certificate verify failed')
            error.verify_code = code
            return error
        self.assertEqual(tls_probe.classify(verify_error(62)), 'mismatch')
        self.assertEqual(tls_probe.classify(verify_error(64)), 'mismatch')  # IP address not in the certificate
        self.assertEqual(tls_probe.classify(verify_error(20)), 'untrusted')
        self.assertEqual(tls_probe.classify(verify_error(10)), 'rejected')  # expired
        self.assertEqual(tls_probe.classify(ssl.SSLError('wrong version number')), 'refused')
        self.assertEqual(tls_probe.classify(EOFError()), 'refused')
        self.assertEqual(tls_probe.classify(ConnectionResetError()), 'refused')
        self.assertEqual(tls_probe.classify(ValueError()), 'protocol-error')


class CheckConfigTest(unittest.TestCase):
    """The endpoint configurations make-tls-check starts, checked without starting them."""

    def properties(self):
        return dict(line.split('=', 1) for line in tls_check.kafka_properties().splitlines() if line)

    def test_kafka_has_no_plaintext_listener_on_the_network(self):
        props = self.properties()
        protocols = dict(item.split(':') for item in props['listener.security.protocol.map'].split(','))
        for listener in props['listeners'].split(','):
            name, address = listener.split('://')
            if protocols[name] != 'SSL':
                self.assertTrue(address.startswith('localhost:'), listener)
        self.assertEqual(props['advertised.listeners'], 'SSL://kafka.cirrus.test:9093')
        self.assertEqual(props['inter.broker.listener.name'], 'SSL')
        self.assertEqual(set(props['ssl.enabled.protocols'].split(',')), {'TLSv1.3', 'TLSv1.2'})
        self.assertEqual(props['ssl.endpoint.identification.algorithm'], 'https')
        self.assertEqual(props['auto.create.topics.enable'], 'false')

    def test_pg_hba_accepts_tcp_only_over_tls(self):
        rules = [line.split() for line in tls_check.pg_hba().splitlines() if line and not line.startswith('#')]
        for rule in rules:
            kind, method = rule[0], rule[-1]
            if kind in ('host', 'hostnossl', 'hostgssenc'):
                self.assertEqual(method, 'reject', rule)
            if kind == 'hostssl':
                self.assertEqual(method, 'scram-sha-256', rule)
        self.assertEqual([r[0] for r in rules], ['local', 'hostssl', 'hostnossl'])

    def test_postgres_args(self):
        args = ' '.join(tls_check.postgres_args())
        for setting in ('ssl=on', 'ssl_min_protocol_version=TLSv1.2', 'hba_file=/tls/pg_hba.conf'):
            self.assertIn(setting, args)

    def test_psql_cases_verify_fully(self):
        for case, expected, dsn, _ in tls_check.psql_cases():
            if case in ('trusted', 'untrusted-ca', 'hostname-mismatch'):
                self.assertIn('sslmode=verify-full sslrootcert=/tls/ca.pem', dsn)
            if case == 'plaintext':
                self.assertIn('sslmode=disable', dsn)

    def test_certificates_cover_the_endpoint_names(self):
        specs = dict(spec.split('=') for spec in tls_check.cert_specs())
        for name in tls_check.PORTS:
            self.assertEqual(specs[name], f'{name}.cirrus.test')
            self.assertNotIn(tls_check.OTHER, specs[name])
        self.assertTrue(all(not v.endswith(tls_check.OTHER) for v in specs.values()))
        self.assertEqual(specs['rogue-impostor'], 'impostor.cirrus.test')

    def test_images_are_pinned_by_digest(self):
        manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())
        for name in ('python', 'kafka', 'postgres'):
            self.assertEqual(tls_check.image(name), manifest['images'][name]['target'])
            self.assertRegex(tls_check.image(name), r'@sha256:[0-9a-f]{64}$')

    def test_tar_owner_and_modes(self):
        data = tls_check.tar_of({'tls/x.key': (b'k', 0o600), 'tls/x.pem': (b'c', 0o644)}, 999, 999)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            members = {m.name: m for m in tar.getmembers()}
        self.assertEqual(members['tls'].mode, 0o700)
        self.assertEqual(members['tls/x.key'].mode, 0o600)
        self.assertEqual({(m.uid, m.gid) for m in members.values()}, {(999, 999)})

    def test_untar_rejects_missing_files(self):
        data = tls_check.tar_of({'ca.pem': (b'c', 0o644)}, 0, 0)
        with mock.patch.object(tls_check, 'docker', return_value=mock.Mock(stdout=data)):
            with self.assertRaisesRegex(RuntimeError, 'did not produce'):
                tls_check.generate_certificates()

    def test_psql_outcomes(self):
        """A plaintext login that succeeds ('f|', ssl off) is 'served' and fails the check."""
        def fake(answers):
            def docker(*args, **kwargs):
                code, text = answers[args[3]]
                return mock.Mock(returncode=code, stdout=text.encode(), stderr=b'')
            return docker
        dsn = {case: dsn for case, _, dsn, _ in tls_check.psql_cases()}
        good = {dsn['trusted']: (0, 't|TLSv1.3'),
                dsn['untrusted-ca']: (2, 'SSL error: certificate verify failed'),
                dsn['hostname-mismatch']: (2, 'server certificate for "x" does not match host name "y"'),
                dsn['plaintext']: (2, 'pg_hba.conf rejects connection for host, no encryption'),
                dsn['channel-binding']: (2, 'FATAL:  SCRAM channel binding check failed'),
                dsn['control-no-verify']: (0, 't|TLSv1.3')}
        with mock.patch.object(tls_check, 'docker', fake(good)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tls_check.run_psql('pg'), [])
        broken = {**good, dsn['plaintext']: (0, 'f|'), dsn['untrusted-ca']: (2, 'could not connect to server')}
        with mock.patch.object(tls_check, 'docker', fake(broken)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tls_check.run_psql('pg'), ['postgres-psql/untrusted-ca: expected rejected, got error',
                                                        'postgres-psql/plaintext: expected refused, got served'])

    def test_kafka_client_settings(self):
        config = kafka_client_probe.client_config('kafka.cirrus.test:9093', '/tls/ca.pem')
        self.assertEqual(config['security.protocol'], 'SSL')
        self.assertEqual(config['ssl.endpoint.identification.algorithm'], 'https')
        self.assertIs(config['enable.ssl.certificate.verification'], True)
        args = mock.Mock(broker='b:1', mismatch='m:1', impostor='i:1', cafile='/ca')
        cases = {case: (expected, config) for case, expected, config in kafka_client_probe.cases(args)}
        self.assertEqual(cases['untrusted-ca'][1]['bootstrap.servers'], 'i:1')
        self.assertEqual(cases['plaintext'][1]['security.protocol'], 'PLAINTEXT')

    def test_kafka_error_summary(self):
        errors = ['b/bootstrap: SSL handshake failed: certificate verify failed (after 3ms in state SSL_HANDSHAKE)',
                  '1/1 brokers are down',
                  'b/bootstrap: SSL handshake failed: certificate verify failed (after 9ms in state SSL_HANDSHAKE)']
        self.assertEqual(kafka_client_probe.summary(errors), 'b/bootstrap: SSL handshake failed: certificate verify failed')


if __name__ == '__main__':
    unittest.main()
