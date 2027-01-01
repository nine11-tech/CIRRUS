"""S03-17 TLS helpers and probes, Python 3.12+ standard library only.

    python3 tls_probe.py wait SPEC_JSON     wait until every endpoint answers a verified TLS probe
    python3 tls_probe.py run SPEC_JSON      run the TLS cases; one line per case, exit 1 on a difference

The helpers are what CIRRUS Python services should use: client_context() verifies the chain
against one CA file and the hostname, server_context() serves TLS 1.2 or newer. The probes
speak just enough of each protocol to prove who answered:

  http      GET /healthz, expects HTTP 200
  kafka     ApiVersions v0, expects error code 0 for our correlation id
  postgres  SSLRequest before the handshake (PostgreSQL's STARTTLS), then a StartupMessage
            that must be answered with an authentication request

Outcomes: ok, untrusted (chain does not lead to the CA), mismatch (hostname or IP address not in
the certificate), rejected (another verification error), refused (connected, but no TLS or no
plaintext service), served (a plaintext request got a protocol answer: any HTTP status line,
whatever the code and however TCP splits it, or a response that starts with HTTP/; a Kafka response; a PostgreSQL authentication request), unreachable (no TCP
connection: closed port or unknown name), protocol-error. An unreachable endpoint never
counts as refused, so a check against a stopped server cannot pass by accident.

SPEC_JSON: {"cafile": PATH, "endpoints": [{"name", "protocol", "host", "port",
"mismatch_host", "impostor": [HOST, PORT], "closed_ports": [PORT, ...]}]}
"""
import json
import socket
import ssl
import struct
import sys
import time

MINIMUM_VERSION = ssl.TLSVersion.TLSv1_2
ACCEPTED_VERSIONS = ('TLSv1.3', 'TLSv1.2')
HOSTNAME_MISMATCH = 62  # X509_V_ERR_HOSTNAME_MISMATCH
IP_ADDRESS_MISMATCH = 64  # X509_V_ERR_IP_ADDRESS_MISMATCH: an IP address not in the certificate
UNTRUSTED_CODES = {2, 18, 19, 20, 21}  # no issuer / self-signed / unable to verify the leaf
PG_SSL_REQUEST = 80877103
PG_GSSENC_REQUEST = 80877104
PG_PROTOCOL_3 = 196608
TIMEOUT = 10


class ProtocolError(Exception):
    """The peer answered, but not with the protocol we expected."""


def client_context(cafile):
    """Verify the server against cafile only (no system CAs), check the hostname, TLS >= 1.2."""
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=cafile)
    context.minimum_version = MINIMUM_VERSION
    return context


def server_context(certfile, keyfile):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = MINIMUM_VERSION
    context.load_cert_chain(certfile, keyfile)
    return context


def unverified_context():
    """A client that checks nothing. Only for the negative control: never use it in a service."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Same floor as client_context(), so the control differs only in verification. Without it
    # the minimum is the platform default (MINIMUM_SUPPORTED on some OpenSSL builds).
    context.minimum_version = MINIMUM_VERSION
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def context_problems(context):
    """Why a client context would not protect a connection; empty when it is safe."""
    problems = []
    if context.verify_mode != ssl.CERT_REQUIRED:
        problems.append('certificate verification is off')
    if not context.check_hostname:
        problems.append('hostname checking is off')
    if context.minimum_version not in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
        problems.append(f'minimum version {context.minimum_version.name} is below TLS 1.2')
    return problems


def recv_exact(sock, size):
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise EOFError('connection closed by the server')
        data += chunk
    return data


# --- protocol talk: prove which service answered -----------------------------------------

STATUS_LINE_LIMIT = 8192  # bytes read while looking for the end of the HTTP status line


class PartialHTTP(ProtocolError):
    """The server began an HTTP response (b'HTTP/') but no complete status line arrived."""


def read_status_line(sock, limit=STATUS_LINE_LIMIT):
    """Read until the first CRLF, however TCP splits it: at most `limit` bytes and, in all,
    no longer than the socket's own timeout. Returns the bytes before CRLF, or everything
    read if the server closed or went quiet first."""
    data = b''
    timeout = sock.gettimeout()
    deadline = None if timeout is None else time.monotonic() + timeout
    while b'\r\n' not in data and len(data) < limit:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            sock.settimeout(left)
        try:
            chunk = sock.recv(limit - len(data))
        except TimeoutError:
            if not data:
                raise
            break
        if not chunk:
            break
        data += chunk
    sock.settimeout(timeout)
    return data.split(b'\r\n', 1)[0]


def http_talk(sock, host):
    sock.sendall(f'GET /healthz HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
    line = read_status_line(sock)
    parts = line.split()
    if len(parts) < 2 or not parts[0].startswith(b'HTTP/') or not parts[1].isdigit():
        if line.startswith(b'HTTP/'):
            raise PartialHTTP(f'incomplete HTTP status line {line[:64]!r}')
        raise ProtocolError('no HTTP status line')
    return int(parts[1]), line.decode(errors='replace')


def kafka_talk(sock, correlation=0x5317):
    client = b'cirrus-tls-check'
    body = struct.pack('!hhih', 18, 0, correlation, len(client)) + client  # ApiVersions v0
    sock.sendall(struct.pack('!i', len(body)) + body)
    size = struct.unpack('!i', recv_exact(sock, 4))[0]
    if not 10 <= size <= 1 << 20:
        raise ProtocolError(f'not a Kafka response (size {size})')
    data = recv_exact(sock, size)
    got, error, count = struct.unpack('!ihi', data[:10])
    if got != correlation or error:
        raise ProtocolError(f'Kafka ApiVersions correlation {got}, error {error}')
    return count


def postgres_startup(sock, user='cirrus', database='cirrus'):
    """Send a StartupMessage; return ('auth', None) or ('error', message)."""
    params = b''.join(k.encode() + b'\0' + v.encode() + b'\0' for k, v in (('user', user), ('database', database)))
    params += b'\0'
    sock.sendall(struct.pack('!ii', 8 + len(params), PG_PROTOCOL_3) + params)
    kind = recv_exact(sock, 1)
    length = struct.unpack('!i', recv_exact(sock, 4))[0]
    if kind not in (b'R', b'E') or not 4 <= length <= 1 << 16:
        raise ProtocolError('not a PostgreSQL response')
    body = recv_exact(sock, length - 4)
    if kind == b'R':
        return 'auth', None
    fields = dict((f[:1], f[1:].decode(errors='replace')) for f in body.split(b'\0') if f)
    return 'error', f'{fields.get(b"C", "?")} {fields.get(b"M", "")}'


def postgres_ssl_request(sock):
    """PostgreSQL's STARTTLS: True when the server agrees to TLS."""
    sock.sendall(struct.pack('!ii', 8, PG_SSL_REQUEST))
    return recv_exact(sock, 1) == b'S'


def talk(protocol, sock, host):
    if protocol == 'http':
        status, line = http_talk(sock, host)
        if status != 200:
            raise ProtocolError(line)
        return line
    if protocol == 'kafka':
        return f'Kafka ApiVersions ok ({kafka_talk(sock)} APIs)'
    if protocol == 'postgres':
        kind, message = postgres_startup(sock)
        if kind != 'auth':
            raise ProtocolError(message)
        return 'PostgreSQL asked for authentication'
    raise ValueError(f'unknown protocol {protocol}')


# --- probes ------------------------------------------------------------------------------

def classify(error):
    if isinstance(error, ssl.SSLCertVerificationError):
        if error.verify_code in (HOSTNAME_MISMATCH, IP_ADDRESS_MISMATCH):
            return 'mismatch'
        return 'untrusted' if error.verify_code in UNTRUSTED_CODES else 'rejected'
    if isinstance(error, (ssl.SSLError, EOFError, ConnectionError, TimeoutError)):
        return 'refused'
    return 'protocol-error'


def connect(host, port, timeout):
    """A TCP connection, or ('unreachable', detail)."""
    try:
        return socket.create_connection((host, port), timeout=timeout), None
    except OSError as error:
        return None, ('unreachable', f'{type(error).__name__}: {error}')


def probe_tls(host, port, context, protocol, timeout=TIMEOUT):
    """Handshake (after SSLRequest for postgres), then talk the protocol. Returns (outcome, detail)."""
    sock, failure = connect(host, port, timeout)
    if failure:
        return failure
    with sock:
        try:
            if protocol == 'postgres' and not postgres_ssl_request(sock):
                return 'refused', 'server declined SSLRequest'
            with context.wrap_socket(sock, server_hostname=host) as tls:
                version = tls.version()
                detail = f'{version} {tls.cipher()[0]}'
                if version not in ACCEPTED_VERSIONS:
                    return 'rejected', f'negotiated {version}'
                try:
                    return 'ok', f'{detail}; {talk(protocol, tls, host)}'
                except (ProtocolError, EOFError, OSError) as error:
                    return 'protocol-error', f'{detail}; {error}'
        except (ssl.SSLError, EOFError, OSError) as error:
            return classify(error), f'{type(error).__name__}: {getattr(error, "verify_message", "") or error}'


def probe_plain(host, port, protocol, timeout=TIMEOUT):
    """Speak the protocol with no TLS at all. A TLS-only endpoint must not answer it."""
    sock, failure = connect(host, port, timeout)
    if failure:
        return failure
    with sock:
        try:
            if protocol == 'http':
                # Any parseable status line, 401/404/500 included, means plaintext HTTP is served.
                # A response that starts like HTTP is plaintext HTTP, even if it stops early.
                try:
                    status, line = http_talk(sock, host)
                except PartialHTTP as error:
                    return 'served', str(error)
                return 'served', line
            if protocol == 'kafka':
                return 'served', f'Kafka ApiVersions answered ({kafka_talk(sock)} APIs)'
            if protocol == 'postgres':
                kind, message = postgres_startup(sock)
                return ('served', 'authentication requested') if kind == 'auth' else ('refused', message)
        except (ProtocolError, EOFError, OSError) as error:
            return 'refused', f'{type(error).__name__}: {error}'
    raise ValueError(f'unknown protocol {protocol}')


def endpoint_cases(endpoint, cafile):
    """(case, expected outcome, probe) for one endpoint. client_context is looked up at call
    time, so a test can swap in a broken client and see the cases fail."""
    host, port, protocol = endpoint['host'], endpoint['port'], endpoint['protocol']
    impostor_host, impostor_port = endpoint['impostor']
    cases = [
        ('trusted', 'ok', lambda: probe_tls(host, port, client_context(cafile), protocol)),
        ('untrusted-ca', 'untrusted',
         lambda: probe_tls(impostor_host, impostor_port, client_context(cafile), protocol)),
        ('hostname-mismatch', 'mismatch',
         lambda: probe_tls(endpoint['mismatch_host'], port, client_context(cafile), protocol)),
        ('plaintext', 'refused', lambda: probe_plain(host, port, protocol)),
        # Negative control: the impostor relays to the real server, so a client that skips
        # verification gets a working connection. The untrusted-ca rejection is therefore
        # caused by the client's verification, not by a broken impostor.
        ('control-no-verify', 'ok',
         lambda: probe_tls(impostor_host, impostor_port, unverified_context(), protocol)),
    ]
    for closed in endpoint.get('closed_ports', ()):
        cases.append((f'port-{closed}-closed', 'unreachable',
                      lambda closed=closed: probe_plain(host, closed, protocol, timeout=3)))
    return cases


def run_cases(spec, out=sys.stdout):
    """Print one line per case; return the failures."""
    failures = []
    for endpoint in spec['endpoints']:
        for case, expected, probe in endpoint_cases(endpoint, spec['cafile']):
            got, detail = probe()
            print(f'endpoint={endpoint["name"]} case={case} expected={expected} got={got} detail="{detail}"',
                  file=out, flush=True)
            if got != expected:
                failures.append(f'{endpoint["name"]}/{case}: expected {expected}, got {got} ({detail})')
    return failures


def wait_ready(spec, timeout=180, sleep=time.sleep):
    deadline = time.monotonic() + timeout
    for endpoint in spec['endpoints']:
        context = client_context(spec['cafile'])
        while True:
            got, detail = probe_tls(endpoint['host'], endpoint['port'], context, endpoint['protocol'], timeout=5)
            if got == 'ok':
                print(f'ready endpoint={endpoint["name"]} {detail}', flush=True)
                break
            if time.monotonic() > deadline:
                raise SystemExit(f'FAIL: {endpoint["name"]} not ready within {timeout} s: {got} {detail}')
            sleep(1)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in ('wait', 'run'):
        raise SystemExit('usage: tls_probe.py (wait|run) SPEC_JSON')
    spec = json.loads(argv[1])
    if argv[0] == 'wait':
        wait_ready(spec)
        return 0
    failures = run_cases(spec)
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
