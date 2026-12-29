"""S03-22: the Kafka keystore from kafka-cert.sh on the pinned broker, configured as the chart does.

    python3 -B scripts/tls/kafka_cert_check.py [--probe-image IMAGE]     (make kafka-cert-check)

Needs Docker and the pinned images in infrastructure/versions.toml; nothing else on the host.

1. The chart is rendered with the fixture (k8s_render.py's pinned helm, no network). The names
   every Kafka client of the chart dials (KAFKA_BOOTSTRAP_SERVERS, the topic Job's BOOTSTRAP, the
   advertised listener) must equal `kafka-cert.sh names`, so the certificate names exactly the
   chart's clients.
2. kafka-cert.sh runs in the pinned Python image (no network, read-only root, no git): a CIRRUS
   CA and broker keystore, and a rogue CA with a rogue keystore for the same names. The CIRRUS
   CA key never leaves that container; only the keystores and CA certificates come back.
3. The pinned Kafka image starts on a private internal network with the rendered StatefulSet's
   environment, the keystore copied to the chart's path (mode 0400, the Kafka user) and ca.pem at
   the chart's truststore path. The network aliases are the three names plus one name that is
   in no certificate.
4. A probe container with confluent-kafka (the services' client, librdkafka) connects:
     names         a client trusting ca.pem gets metadata through each of the three names
     rogue-ca      a client trusting only the rogue CA is rejected
     mismatch      a client trusting ca.pem but dialling a name not in the certificate is rejected
     plaintext     a plaintext client is refused
   On a second internal network an impostor (openssl s_server) serves the rogue keystore under
   the same three names:
     impostor      a client trusting ca.pem is rejected (the names match; only the CA differs)
     control       openssl s_client trusting the rogue CA verifies the impostor, so the
                   rejection above is the CA's doing
5. Every container and network is removed, also on failure.

The probe image is the pinned Python image with confluent-kafka installed from the hashed lock
tests/kafka/requirements.lock (as make tls-check does: it needs PyPI once). --probe-image names a
local image that already has confluent-kafka and openssl instead; nothing is installed then.
Prints one line per case and exits 1 on any difference.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
sys.path.insert(0, str(HERE))
import k8s_render  # noqa: E402
import tls_check  # noqa: E402

RUN = uuid.uuid4().hex[:10]
PREFIX = f'cirrus-kafka-cert-{RUN}'
NETWORK, IMPOSTOR_NETWORK = f'{PREFIX}-net', f'{PREFIX}-impostor-net'
LABEL = f'cirrus.kafka-cert-check={RUN}'
HARDENING = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--label', LABEL]
NOBODY, KAFKA_USER = 65534, 1000
MISMATCH = 'kafka.not-in-certificate.invalid'
BOOTSTRAP_SETTINGS = ('KAFKA_BOOTSTRAP_SERVERS', 'CIRRUS_KAFKA_BOOTSTRAP', 'BOOTSTRAP')
PROBE_FILES = ('kafka_client_probe.py', 'kafka_cert_probe.py')
# Built, so the secret scan does not read the marker as a committed key.
PKCS8_BEGIN = b'-----BEGIN ' + b'PRIVATE KEY-----'


def hosts(value):
    """Host names of a Kafka address list such as a:9092,b:9092 or TLS://a:9092."""
    found = set()
    for item in (value or '').split(','):
        item = item.strip().split('://', 1)[-1]
        if item:
            found.add(item.rsplit(':', 1)[0])
    return found


def client_names(docs):
    """Every name a Kafka client of the rendered chart dials, and the broker's advertised name."""
    names = set()
    for _, _, spec in k8s_render.workloads(docs):
        for container in k8s_render.containers(spec):
            for entry in container.get('env') or []:
                if entry.get('name') in BOOTSTRAP_SETTINGS:
                    names |= hosts(entry.get('value'))
                elif entry.get('name') == 'KAFKA_ADVERTISED_LISTENERS':
                    names |= hosts(entry.get('value'))
    return names


def broker_environment(docs):
    """The rendered Kafka StatefulSet container's environment, and its keystore and CA paths."""
    for doc, name, spec in k8s_render.workloads(docs):
        if name == k8s_render.KAFKA and doc.get('kind') == 'StatefulSet':
            env = {e['name']: e['value'] for e in spec['containers'][0]['env'] if 'value' in e}
            return env
    raise RuntimeError('the rendered chart has no cirrus-kafka StatefulSet')


def script_names(namespace=k8s_render.NAMESPACE):
    result = subprocess.run(['sh', str(HERE / 'kafka-cert.sh'), 'names', namespace], capture_output=True,
                            text=True, check=False)
    if result.returncode:
        # Without OpenSSL 3 on this host, ask the pinned image.
        result = tls_check.docker('run', '--rm', '-i', '--network', 'none', '--read-only', *HARDENING,
                                  '--user', f'{NOBODY}:{NOBODY}', tls_check.image('python'), 'sh', '-s', '--',
                                  'names', namespace, data=(HERE / 'kafka-cert.sh').read_bytes())
        return set(result.stdout.decode().split())
    return set(result.stdout.split())


# The CIRRUS CA key is made and used inside this one container; the tar holds public files and
# the two keystores only.
ISSUE = r'''set -eu
cd /tmp
mkdir -m 700 ca out rogue-ca rogue-out
sh /tmp/kafka-cert.sh ca ca >&2
sh /tmp/kafka-cert.sh issue ca out >&2
sh /tmp/kafka-cert.sh ca rogue-ca >&2
sh /tmp/kafka-cert.sh issue rogue-ca rogue-out >&2
cp out/keystore.pem keystore.pem; cp out/ca.pem ca.pem
cp rogue-out/keystore.pem rogue-keystore.pem; cp rogue-ca/ca.pem rogue-ca.pem
stat -c '%n %a' ca/ca.key out/keystore.pem out/ca.pem >&2
ls -A out >&2
tar -cf - keystore.pem ca.pem rogue-keystore.pem rogue-ca.pem
'''


def issue():
    script = (HERE / 'kafka-cert.sh').read_bytes()
    result = tls_check.docker('run', '--rm', '-i', '--name', f'{PREFIX}-issue', '--network', 'none', '--read-only',
                              '--tmpfs', '/tmp:mode=1777', '--user', f'{NOBODY}:{NOBODY}', '-e', 'CIRRUS_CERT_NO_GIT=1',
                              *HARDENING, tls_check.image('python'), 'sh', '-c',
                              f'cat > /tmp/kafka-cert.sh && {ISSUE}', data=script)
    report = result.stderr.decode(errors='replace')
    modes = dict(line.split() for line in report.splitlines() if line.startswith(('ca/', 'out/')) and ' ' in line)
    listing = [line for line in report.splitlines() if line in ('ca.pem', 'keystore.pem', 'ca.key')]
    files = tls_check.untar(result.stdout)
    problems = []
    if modes != {'ca/ca.key': '600', 'out/keystore.pem': '600', 'out/ca.pem': '644'}:
        problems.append(f'file modes: {modes}')
    if sorted(listing) != ['ca.pem', 'keystore.pem']:
        problems.append(f'OUT_DIR holds {sorted(listing)}, expected ca.pem and keystore.pem only')
    keystore = files.get('keystore.pem', b'')
    if not keystore.startswith(PKCS8_BEGIN) or keystore.count(b'-----BEGIN CERTIFICATE-----') != 1:
        problems.append('keystore.pem is not an unencrypted PKCS#8 key followed by the certificate')
    if any(b'PRIVATE KEY' in files.get(name, b'') for name in ('ca.pem', 'rogue-ca.pem')):
        problems.append('a CA file holds a private key')
    print(f'case=issue expected=ok got={"fail" if problems else "ok"} files={sorted(files)}', flush=True)
    return files, problems


def start_broker(env, files, created):
    container = f'{PREFIX}-kafka'
    keystore_path = env['KAFKA_SSL_KEYSTORE_LOCATION'].lstrip('/')
    truststore_path = env['KAFKA_SSL_TRUSTSTORE_LOCATION'].lstrip('/')
    names = sorted(script_names())
    aliases = [f'--network-alias={name}' for name in [*names, MISMATCH]]
    environment = [arg for key, value in sorted(env.items()) for arg in ('-e', f'{key}={value}')]
    tls_check.docker('create', '--name', container, '--user', f'{KAFKA_USER}:{KAFKA_USER}', '--network', NETWORK,
                     *aliases, *HARDENING, '--memory', '1g', '--tmpfs', f'/var/lib/kafka:uid={KAFKA_USER},mode=0700',
                     '--tmpfs', '/tmp:mode=1777', *environment, tls_check.image('kafka'))
    created.append(container)
    tar = tls_check.tar_of({keystore_path: (files['keystore.pem'], 0o400),
                            truststore_path: (files['ca.pem'], 0o644)}, KAFKA_USER, KAFKA_USER)
    tls_check.docker('cp', '-a', '-', f'{container}:/', data=tar)
    tls_check.docker('start', container)
    return container


def start_impostor(files, created):
    """openssl s_server with the rogue keystore, under the three names on its own network."""
    container = f'{PREFIX}-impostor'
    aliases = [f'--network-alias={name}' for name in sorted(script_names())]
    tls_check.docker('create', '--name', container, '--user', f'{NOBODY}:{NOBODY}', '--network', IMPOSTOR_NETWORK,
                     *aliases, *HARDENING, '--memory', '64m', tls_check.image('python'), 'openssl', 's_server',
                     '-accept', '9092', '-cert', '/tls/rogue-keystore.pem', '-key', '/tls/rogue-keystore.pem',
                     '-quiet')
    created.append(container)
    tls_check.docker('cp', '-a', '-', f'{container}:/', data=tls_check.tar_of(
        {'tls/rogue-keystore.pem': (files['rogue-keystore.pem'], 0o400)}, NOBODY, NOBODY))
    tls_check.docker('start', container)


def start_probe(name, network, files, probe_image, created):
    container = f'{PREFIX}-{name}'
    image = probe_image or tls_check.image('python')
    tls_check.docker('create', '--name', container, '--user', f'{NOBODY}:{NOBODY}', '-e', 'HOME=/tmp',
                     '-e', 'PYTHONPATH=/tmp/pylib', '--memory', '512m', *HARDENING, '--entrypoint', 'sleep',
                     image, '3600')
    created.append(container)
    app = {f'app/{n}': ((HERE / n).read_bytes(), 0o644) for n in PROBE_FILES}
    app['app/requirements.lock'] = (tls_check.KAFKA_LOCK.read_bytes(), 0o644)
    app['tls/ca.pem'] = (files['ca.pem'], 0o644)
    app['tls/rogue-ca.pem'] = (files['rogue-ca.pem'], 0o644)
    tls_check.docker('cp', '-a', '-', f'{container}:/', data=tls_check.tar_of(app, NOBODY, NOBODY))
    tls_check.docker('start', container)
    if not probe_image:
        tls_check.docker('exec', container, 'python3', '-m', 'pip', 'install', '--quiet', '--no-cache-dir',
                         '--disable-pip-version-check', '--require-hashes', '--only-binary', ':all:',
                         '--target', '/tmp/pylib', '-r', '/app/requirements.lock')
    tls_check.docker('network', 'connect', network, container)
    tls_check.docker('network', 'disconnect', 'bridge', container)
    return container


def probe(container, mode, names):
    spec = json.dumps({'mode': mode, 'names': sorted(names), 'port': 9092, 'mismatch': MISMATCH,
                       'cafile': '/tls/ca.pem', 'rogue_cafile': '/tls/rogue-ca.pem'})
    return tls_check.show(tls_check.docker('exec', container, 'python3', '-B', '/app/kafka_cert_probe.py', spec,
                                           check=False))


def run(probe_image=None):
    created, networks = [], []
    try:
        status, out, err = k8s_render.helm(ROOT)
        if status:
            print(f'FAIL: helm (exit {status}): {err.strip()[-1000:]}', file=sys.stderr)
            return 1
        docs = k8s_render.parse_converted(out)
        chart, script = client_names(docs), script_names()
        same = chart == script
        print(f'case=names expected=equal got={"equal" if same else "different"} chart={sorted(chart)} '
              f'script={sorted(script)}', flush=True)
        failures = [] if same else [f'kafka-cert.sh names {sorted(script)} != chart clients {sorted(chart)}']
        files, problems = issue()
        failures += problems
        for network in (NETWORK, IMPOSTOR_NETWORK):
            tls_check.docker('network', 'create', '--internal', '--label', LABEL, network)
            networks.append(network)
        start_broker(broker_environment(docs), files, created)
        start_impostor(files, created)
        client = start_probe('probe', NETWORK, files, probe_image, created)
        outsider = start_probe('impostor-probe', IMPOSTOR_NETWORK, files, probe_image, created)
        failures += probe(client, 'broker', script)
        failures += probe(outsider, 'impostor', script)
        if failures:
            logs = tls_check.docker('logs', '--tail', '40', f'{PREFIX}-kafka', check=False)
            sys.stderr.write(logs.stdout.decode(errors='replace')[-4000:] + logs.stderr.decode(errors='replace')[-4000:])
            print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
            return 1
        print('status=ok kafka-cert.sh keystore served by the pinned broker; ca.pem trusted, rogue CA refused')
        return 0
    finally:
        for container in reversed(created):
            tls_check.docker('rm', '-f', '-v', container, check=False)  # -v: and its anonymous volumes
        for network in networks:
            tls_check.docker('network', 'rm', network, check=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--probe-image', help='local image that already has confluent-kafka and openssl')
    args = parser.parse_args(argv)
    try:
        return run(args.probe_image)
    except (RuntimeError, subprocess.TimeoutExpired, OSError, KeyError) as error:
        print(f'FAIL: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
