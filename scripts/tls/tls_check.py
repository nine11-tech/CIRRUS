"""S03-17 TLS check: sample endpoints with TLS on, a local test CA, and the cases that must fail.

    python3 scripts/tls/tls_check.py          (make tls-check)

Needs Docker and the pinned images in infrastructure/versions.toml; nothing else on the host.

1. make-test-ca.sh runs in the pinned Python image (no network, read-only) and streams back a
   tar: a test CA, a server certificate per endpoint, and an impostor certificate from a
   second, untrusted CA. The CA keys are deleted inside that container; nothing is written
   to the host disk. Certificates reach the other containers with `docker cp` from memory.
2. On a private internal Docker network (no route out) it starts:
     https     the sample HTTPS server (TLS 1.2+ only, no plain-HTTP listener)
     kafka     the pinned broker with one SSL listener for clients and brokers; the KRaft
               controller listener is bound to the container's loopback only
     postgres  the pinned server with ssl=on, TLS 1.2 minimum and a pg_hba that accepts only
               hostssl (every non-TLS TCP connection is rejected)
     impostor  a man in the middle holding the untrusted certificate, relaying to all three
     probe     the client side: tls_probe.py (stdlib) and confluent-kafka from the hashed lock
3. For every endpoint: a client trusting the test CA connects and the hostname is verified;
   the impostor's untrusted certificate is rejected; a name not in the certificate is
   rejected; a plaintext connection is refused; a client with verification off is fooled by
   the impostor (the negative control); extra plaintext ports are closed. The same cases run
   with the real clients: psql (libpq) and confluent-kafka (librdkafka).
4. Every container and the network are removed, also on failure or Ctrl-C.

Prints one line per case and exits 1 on any difference.
"""
import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import tomllib
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DOMAIN = 'cirrus.test'
OTHER = 'other.test'  # resolves to the same containers, but is in no certificate
RUN = uuid.uuid4().hex[:10]
PREFIX = f'cirrus-tls-check-{RUN}'
NETWORK = f'{PREFIX}-net'
LABEL = f'cirrus.tls-check={RUN}'
HARDENING = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--label', LABEL]
NOBODY, KAFKA_USER, POSTGRES_USER = 65534, 1000, 999  # users of the pinned images
PORTS = {'https': 8443, 'kafka': 9093, 'postgres': 5432}
PROTOCOLS = {'https': 'http', 'kafka': 'kafka', 'postgres': 'postgres'}
CLOSED_PORTS = {'https': [80, 8080], 'kafka': [9092, 9094], 'postgres': []}
APP_FILES = ('tls_probe.py', 'sample_https_server.py', 'impostor.py', 'kafka_client_probe.py')
KAFKA_LOCK = ROOT / 'tests/kafka/requirements.lock'
TIMEOUT = 300


def image(name):
    manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return manifest['images'][name]['target']


def host(name, domain=DOMAIN):
    return f'{name}.{domain}'


def cert_specs():
    specs = [f'{name}={host(name)}' for name in PORTS]
    return specs + [f'rogue-impostor={host("impostor")}']


def kafka_properties():
    """SSL is the only listener reachable from the network. The single-node KRaft controller
    listens on loopback inside the container; a multi-node cluster needs SSL there too."""
    return '\n'.join([
        'process.roles=broker,controller',
        'node.id=1',
        'controller.quorum.voters=1@localhost:9094',
        'controller.listener.names=CONTROLLER',
        'listeners=SSL://0.0.0.0:9093,CONTROLLER://localhost:9094',
        f'advertised.listeners=SSL://{host("kafka")}:9093',
        'listener.security.protocol.map=SSL:SSL,CONTROLLER:PLAINTEXT',
        'inter.broker.listener.name=SSL',
        'ssl.keystore.type=PEM',
        'ssl.keystore.location=/tls/kafka-keystore.pem',
        'ssl.truststore.type=PEM',
        'ssl.truststore.location=/tls/ca.pem',
        'ssl.protocol=TLSv1.3',
        'ssl.enabled.protocols=TLSv1.3,TLSv1.2',
        'ssl.endpoint.identification.algorithm=https',
        'ssl.client.auth=none',
        'auto.create.topics.enable=false',
        'offsets.topic.replication.factor=1',
        'transaction.state.log.replication.factor=1',
        'transaction.state.log.min.isr=1',
        'log.dirs=/tmp/kraft-logs',
        '',
    ])


def pg_hba():
    """TLS or nothing over TCP; the unix socket is only for the image's own init scripts."""
    return '\n'.join([
        '# TYPE     DATABASE  USER  ADDRESS  METHOD',
        'local      all       all            trust',
        'hostssl    all       all   all      scram-sha-256',
        'hostnossl  all       all   all      reject',
        '',
    ])


def postgres_args():
    return ['postgres', '-c', 'ssl=on', '-c', 'ssl_cert_file=/tls/postgres.pem',
            '-c', 'ssl_key_file=/tls/postgres.key', '-c', 'ssl_min_protocol_version=TLSv1.2',
            '-c', 'hba_file=/tls/pg_hba.conf', '-c', 'password_encryption=scram-sha-256']


def tar_of(files, uid, gid):
    """A tar of {path: (bytes, mode)} owned by uid:gid, with its directories (mode 0700)."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        directories = sorted({str(Path(p).parent) for p in files} - {'.'})
        for path in directories:
            info = tarfile.TarInfo(path)
            info.type, info.mode, info.uid, info.gid = tarfile.DIRTYPE, 0o700, uid, gid
            tar.addfile(info)
        for path, (data, mode) in sorted(files.items()):
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.uid, info.gid = len(data), mode, uid, gid
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def untar(data):
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                files[Path(member.name).name] = tar.extractfile(member).read()
    return files


def docker(*args, data=None, check=True, timeout=TIMEOUT):
    result = subprocess.run(['docker', *args], input=data, capture_output=True, timeout=timeout, check=False)
    if check and result.returncode:
        raise RuntimeError(f'docker {args[0]} failed: {result.stderr.decode(errors="replace").strip()}')
    return result


def generate_certificates():
    script = (HERE / 'make-test-ca.sh').read_bytes()
    result = docker('run', '--rm', '-i', '--name', f'{PREFIX}-ca', '--network', 'none', '--read-only',
                    '--tmpfs', '/tmp:mode=1777', '--user', f'{NOBODY}:{NOBODY}', *HARDENING,
                    image('python'), 'sh', '-s', '--', '--tar', *cert_specs(), data=script)
    files = untar(result.stdout)
    for name in ('ca.pem', 'rogue-ca.pem', *(f'{n}.{e}' for n in (*PORTS, 'rogue-impostor') for e in ('pem', 'key'))):
        if name not in files:
            raise RuntimeError(f'make-test-ca.sh did not produce {name}')
    if any(name.endswith('ca-key') for name in files):
        raise RuntimeError('make-test-ca.sh left a CA private key behind')
    return files


def app_files():
    return {f'app/{name}': ((HERE / name).read_bytes(), 0o644) for name in APP_FILES}


def create(name, user, files, args, aliases=(), extra=()):
    """docker create, copy the files in from memory, docker start."""
    container = f'{PREFIX}-{name}'
    network = ['--network', NETWORK] + [f'--network-alias={alias}' for alias in aliases]
    docker('create', '--name', container, '--user', f'{user}:{user}', *network, *HARDENING, *extra, *args)
    docker('cp', '-a', '-', f'{container}:/', data=tar_of(files, user, user))
    docker('start', container)
    return container


def start_endpoints(certs, created):
    def tls(*names):
        return {f'tls/{n}': (certs[n], 0o600 if n.endswith('.key') else 0o644) for n in names}

    aliases = {name: (host(name), host(name, OTHER)) for name in PORTS}
    python = image('python')
    created.append(create('https', NOBODY, {**app_files(), **tls('ca.pem', 'https.pem', 'https.key')},
                          ['--memory', '128m', python, 'python3', '/app/sample_https_server.py', '--port', '8443',
                           '--cert', '/tls/https.pem', '--key', '/tls/https.key'], aliases['https']))
    keystore = certs['kafka.key'] + certs['kafka.pem']
    kafka_files = {**tls('ca.pem'), 'tls/kafka-keystore.pem': (keystore, 0o600),
                   'tls/server.properties': (kafka_properties().encode(), 0o644)}
    start = ('/opt/kafka/bin/kafka-storage.sh format --ignore-formatted -c /tls/server.properties '
             '-t "$(/opt/kafka/bin/kafka-storage.sh random-uuid)" >/dev/null '
             '&& exec /opt/kafka/bin/kafka-server-start.sh /tls/server.properties')
    created.append(create('kafka', KAFKA_USER, kafka_files,
                          ['--memory', '1g', '-e', 'KAFKA_HEAP_OPTS=-Xms256m -Xmx512m', '--entrypoint', 'sh',
                           image('kafka'), '-c', start], aliases['kafka']))
    login = secrets.token_urlsafe(24)
    pg_files = {**tls('ca.pem', 'postgres.pem', 'postgres.key'),
                'tls/pg_hba.conf': (pg_hba().encode(), 0o600),
                'tls/db-login': (login.encode(), 0o600),
                'tls/pgpass': (f'*:*:*:cirrus:{login}\n'.encode(), 0o600)}
    created.append(create('postgres', POSTGRES_USER, pg_files,
                          ['--memory', '256m', '-e', 'POSTGRES_USER=cirrus', '-e', 'POSTGRES_DB=cirrus',
                           '-e', 'POSTGRES_PASSWORD_FILE=/tls/db-login', image('postgres'), *postgres_args()],
                          aliases['postgres']))
    routes = [f'{PORTS[n]}={PROTOCOLS[n]}:{host(n)}:{PORTS[n]}' for n in PORTS]
    created.append(create('impostor', NOBODY, {**app_files(), **tls('ca.pem', 'rogue-impostor.pem', 'rogue-impostor.key')},
                          ['--memory', '128m', python, 'python3', '/app/impostor.py', '--cert', '/tls/rogue-impostor.pem',
                           '--key', '/tls/rogue-impostor.key', '--cafile', '/tls/ca.pem', *routes],
                          [host('impostor')]))


def start_probe(certs, created):
    """The client container: confluent-kafka is installed from the hashed lock while it is still
    on the default bridge network, then it moves to the internal network only."""
    container = f'{PREFIX}-probe'
    files = {**app_files(), 'tls/ca.pem': (certs['ca.pem'], 0o644),
             'app/requirements.lock': (KAFKA_LOCK.read_bytes(), 0o644)}
    docker('create', '--name', container, '--user', f'{NOBODY}:{NOBODY}', '-e', 'HOME=/tmp',
           '-e', 'PYTHONPATH=/tmp/pylib', '--memory', '512m', *HARDENING, image('python'), 'sleep', '3600')
    created.append(container)
    docker('cp', '-a', '-', f'{container}:/', data=tar_of(files, NOBODY, NOBODY))
    docker('start', container)
    docker('exec', container, 'python3', '-m', 'pip', 'install', '--quiet', '--no-cache-dir', '--disable-pip-version-check',
           '--require-hashes', '--only-binary', ':all:', '--target', '/tmp/pylib', '-r', '/app/requirements.lock')
    docker('network', 'connect', NETWORK, container)
    docker('network', 'disconnect', 'bridge', container)
    return container


def probe_spec():
    return {'cafile': '/tls/ca.pem', 'endpoints': [
        {'name': name, 'protocol': PROTOCOLS[name], 'host': host(name), 'port': PORTS[name],
         'mismatch_host': host(name, OTHER), 'impostor': [host('impostor'), PORTS[name]],
         'closed_ports': CLOSED_PORTS[name]} for name in PORTS]}


def psql_cases():
    """(case, expected, libpq connection string, text the outcome must contain)."""
    base = 'port=5432 dbname=cirrus user=cirrus passfile=/tls/pgpass connect_timeout=10'
    verify = 'sslmode=verify-full sslrootcert=/tls/ca.pem'
    return [
        ('trusted', 'ok', f'host={host("postgres")} {base} {verify}', 't|TLSv1.3'),
        ('untrusted-ca', 'rejected', f'host={host("impostor")} {base} {verify}', 'certificate verify failed'),
        ('hostname-mismatch', 'rejected', f'host={host("postgres", OTHER)} {base} {verify}', 'does not match host name'),
        ('plaintext', 'refused', f'host={host("postgres")} {base} sslmode=disable', 'no encryption'),
        # sslmode=require without sslrootcert encrypts but verifies no certificate. SCRAM channel
        # binding (libpq's default channel_binding=prefer) still notices the relay, because the
        # impostor's certificate is not the one the server signed its proof with.
        ('channel-binding', 'rejected', f'host={host("impostor")} {base} sslmode=require',
         'channel binding check failed'),
        # With channel binding off as well, nothing is verified: the impostor wins.
        ('control-no-verify', 'ok', f'host={host("impostor")} {base} sslmode=require channel_binding=disable',
         't|TLSv1.3'),
    ]


def run_psql(container):
    failures = []
    query = 'select ssl, version from pg_stat_ssl where pid = pg_backend_pid()'
    for case, expected, dsn, needle in psql_cases():
        result = docker('exec', container, 'psql', dsn, '-Atc', query, check=False, timeout=60)
        text = (result.stdout + result.stderr).decode(errors='replace').strip().replace('\n', ' ')
        if result.returncode == 0:  # connected: over TLS ('t|TLSv1.3') or, if misconfigured, without ('f|')
            got = 'ok' if needle in text else 'served' if text.startswith('f|') else 'unexpected-answer'
        else:
            got = expected if expected != 'ok' and needle in text else 'error'
        print(f'endpoint=postgres-psql case={case} expected={expected} got={got} detail="{text}"', flush=True)
        if got != expected:
            failures.append(f'postgres-psql/{case}: expected {expected}, got {got}')
    return failures


def show(result):
    sys.stdout.write(result.stdout.decode(errors='replace'))
    sys.stdout.flush()
    if result.returncode == 0:
        return []
    lines = [line.strip() for line in result.stderr.decode(errors='replace').splitlines()]
    return [line for line in lines if line and line != 'FAIL:'] or [f'exit {result.returncode}']


def run():
    created = []
    try:
        certs = generate_certificates()
        print(f'certificates={len(certs)} (test CA, rogue CA, {len(PORTS)} servers, 1 impostor) run={RUN}', flush=True)
        docker('network', 'create', '--internal', '--label', LABEL, NETWORK)
        start_endpoints(certs, created)
        probe = start_probe(certs, created)
        spec = json.dumps(probe_spec())
        ready = docker('exec', probe, 'python3', '/app/tls_probe.py', 'wait', spec, check=False)
        if show(ready):
            print('FAIL: endpoints did not come up', file=sys.stderr)
            return 1
        failures = show(docker('exec', probe, 'python3', '/app/tls_probe.py', 'run', spec, check=False))
        failures += show(docker('exec', probe, 'python3', '/app/kafka_client_probe.py', '--cafile', '/tls/ca.pem',
                                '--broker', f'{host("kafka")}:9093', '--mismatch', f'{host("kafka", OTHER)}:9093',
                                '--impostor', f'{host("impostor")}:9093', check=False))
        failures += run_psql(f'{PREFIX}-postgres')
        if failures:
            print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
            return 1
        print('status=ok endpoints=https,kafka,postgres')
        return 0
    finally:
        for container in reversed(created):
            docker('rm', '-f', container, check=False)
        docker('network', 'rm', NETWORK, check=False)


def main():
    try:
        return run()
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as error:
        print(f'FAIL: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
