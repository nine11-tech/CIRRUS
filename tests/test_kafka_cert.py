"""S03-22 Kafka broker certificate, offline: kafka-cert.sh with the local OpenSSL 3, and the parts of
kafka_cert_check.py that need no Docker (the chart's client names, the issue report).

The broker itself (the pinned Kafka image with the keystore) is `make kafka-cert-check`.
"""
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/tls/kafka-cert.sh'
sys.path.insert(0, str(ROOT / 'scripts/tls'))
import kafka_cert_check as check  # noqa: E402

NAMES = ['cirrus-kafka', 'cirrus-kafka.cirrus.svc.cluster.local',
         'cirrus-kafka-0.cirrus-kafka.cirrus.svc.cluster.local']
ISOLATED_GIT = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def openssl3():
    if not shutil.which('openssl'):
        return False
    return subprocess.run(['openssl', 'version'], capture_output=True, text=True).stdout.startswith('OpenSSL 3')


needs_openssl = unittest.skipUnless(openssl3(), 'needs the OpenSSL 3 command line')


def run_script(*args, env=None):
    return subprocess.run(['sh', str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                          env={**os.environ, **ISOLATED_GIT, **(env or {})})


def verify(ca_pem, crt, *options):
    result = subprocess.run(['openssl', 'verify', '-x509_strict', '-purpose', 'sslserver', '-CAfile', str(ca_pem),
                             *options, str(crt)], capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def hand_sign(ca_dir, san, work):
    """A leaf signed with the CA key directly, past every check of the script."""
    subprocess.run(['openssl', 'req', '-new', '-noenc', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                    '-subj', '/CN=forged', '-keyout', str(work / 'f.key'), '-out', str(work / 'f.csr')],
                   capture_output=True, check=True)
    (work / 'f.ext').write_text(f'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\nsubjectAltName={san}\n')
    subprocess.run(['openssl', 'x509', '-req', '-in', str(work / 'f.csr'), '-CA', str(ca_dir / 'ca.pem'),
                    '-CAkey', str(ca_dir / 'ca.key'), '-days', '1', '-extfile', str(work / 'f.ext'),
                    '-out', str(work / 'f.crt')], capture_output=True, check=True)
    return work / 'f.crt'


def split_keystore(path, work):
    text = path.read_text()
    key = text[:text.index('-----BEGIN CERTIFICATE-----')]
    (work / 'leaf.pem').write_text(text[len(key):])
    return key, work / 'leaf.pem'


class Dirs:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix='cirrus-kafkacert-'))
        self.count = 0

    def new(self):
        self.count += 1
        path = self.root / f'd{self.count}'
        path.mkdir()
        return path

    def close(self):
        shutil.rmtree(self.root)


@needs_openssl
class KafkaCertScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dirs = Dirs()
        cls.ca, cls.out = cls.dirs.new(), cls.dirs.new()
        for args in (('ca', cls.ca), ('issue', cls.ca, cls.out)):
            result = run_script(*args)
            assert result.returncode == 0, result.stderr

    @classmethod
    def tearDownClass(cls):
        cls.dirs.close()

    def test_names_default_and_namespace(self):
        self.assertEqual(run_script('names').stdout.split(), NAMES)
        self.assertEqual(run_script('names', 'demo').stdout.split(),
                         ['cirrus-kafka', 'cirrus-kafka.demo.svc.cluster.local',
                          'cirrus-kafka-0.cirrus-kafka.demo.svc.cluster.local'])
        for bad in ('Cirrus', '-x', 'x-', 'a.b', 'a' * 64, 'a b'):
            self.assertEqual(run_script('names', bad).returncode, 2, bad)

    def test_ha_brokers_add_every_pod_name(self):
        # S03-23 (#60): CIRRUS_KAFKA_BROKERS=3 for the opt-in HA chart; unset or 1 is the x1 list.
        pods = [f'cirrus-kafka-{i}.cirrus-kafka.cirrus.svc.cluster.local' for i in range(3)]
        self.assertEqual(run_script('names', env={'CIRRUS_KAFKA_BROKERS': '1'}).stdout.split(), NAMES)
        self.assertEqual(run_script('names', env={'CIRRUS_KAFKA_BROKERS': '3'}).stdout.split(), NAMES[:2] + pods)
        for bad in ('0', '4', '03', 'x', '-1', ' 3'):
            with self.subTest(bad=bad):
                result = run_script('names', env={'CIRRUS_KAFKA_BROKERS': bad})
                self.assertEqual((result.returncode, result.stdout), (2, ''), bad)
                self.assertIn('CIRRUS_KAFKA_BROKERS must be 1, 2 or 3', result.stderr)

    def test_ha_keystore_names_every_broker_and_a_bad_count_writes_nothing(self):
        ca, out = self.dirs.new(), self.dirs.new()
        env = {'CIRRUS_KAFKA_BROKERS': '3'}
        for args in (('ca', ca), ('issue', ca, out)):
            result = run_script(*args, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        _, leaf = split_keystore(out / 'keystore.pem', self.dirs.new())
        for i in range(3):
            name = f'cirrus-kafka-{i}.cirrus-kafka.cirrus.svc.cluster.local'
            self.assertEqual(verify(ca / 'ca.pem', leaf, '-verify_hostname', name)[0], 0, name)
        self.assertNotEqual(verify(ca / 'ca.pem', leaf, '-verify_hostname',
                                   'cirrus-kafka-3.cirrus-kafka.cirrus.svc.cluster.local')[0], 0)
        empty = self.dirs.new()
        self.assertEqual(run_script('issue', ca, empty, env={'CIRRUS_KAFKA_BROKERS': '9'}).returncode, 2)
        self.assertEqual(os.listdir(empty), [])

    def test_output_files_and_modes(self):
        self.assertEqual(sorted(os.listdir(self.ca)), ['ca.key', 'ca.pem'])
        self.assertEqual(sorted(os.listdir(self.out)), ['ca.pem', 'keystore.pem'], 'the CA key must not be in OUT_DIR')
        modes = {p: oct(os.stat(p).st_mode & 0o777) for p in
                 (self.ca, self.ca / 'ca.key', self.out, self.out / 'keystore.pem', self.out / 'ca.pem')}
        self.assertEqual(list(modes.values()), ['0o700', '0o600', '0o700', '0o600', '0o644'])
        self.assertEqual((self.out / 'ca.pem').read_bytes(), (self.ca / 'ca.pem').read_bytes())
        self.assertNotIn(b'PRIVATE KEY', (self.out / 'ca.pem').read_bytes())

    def test_keystore_is_pkcs8_key_then_certificate(self):
        work = self.dirs.new()
        key, leaf = split_keystore(self.out / 'keystore.pem', work)
        self.assertTrue(key.startswith('-----BEGIN ' + 'PRIVATE KEY-----'), 'unencrypted PKCS#8')
        self.assertEqual((self.out / 'keystore.pem').read_text().count('BEGIN'), 2)
        pub_key = subprocess.run(['openssl', 'pkey', '-pubout'], input=key, capture_output=True, text=True).stdout
        pub_cert = subprocess.run(['openssl', 'x509', '-in', str(leaf), '-noout', '-pubkey'], capture_output=True,
                                  text=True).stdout
        self.assertEqual(pub_key, pub_cert)

    def test_leaf_names_exactly_the_chart_names(self):
        work = self.dirs.new()
        _, leaf = split_keystore(self.out / 'keystore.pem', work)
        text = subprocess.run(['openssl', 'x509', '-in', str(leaf), '-noout', '-ext',
                               'subjectAltName,extendedKeyUsage,basicConstraints'], capture_output=True, text=True).stdout
        self.assertEqual(re.findall(r'DNS:([^,\s]+)', text), NAMES)
        self.assertNotIn('IP Address', text)
        self.assertIn('TLS Web Server Authentication', text)
        self.assertIn('CA:FALSE', text)
        for name in NAMES:
            self.assertEqual(verify(self.ca / 'ca.pem', leaf, '-verify_hostname', name)[0], 0, name)
        self.assertNotEqual(verify(self.ca / 'ca.pem', leaf, '-verify_hostname', 'cirrus-kafka.other')[0], 0)

    def test_constraints_refuse_other_names_and_every_address(self):
        """The CA key used by hand: only names inside the two subtrees verify."""
        work = self.dirs.new()
        for san in ('DNS:evil.example', 'DNS:cirrus-kafka.other.svc.cluster.local', 'DNS:cluster.local',
                    'DNS:kafka', 'IP:10.42.0.5', 'IP:127.0.0.1', 'IP:::1', 'IP:fd00::1',
                    'DNS:cirrus-kafka,IP:10.42.0.5'):
            self.assertNotEqual(verify(self.ca / 'ca.pem', hand_sign(self.ca, san, work))[0], 0, san)

    def test_the_documented_subtree_limit(self):
        """A DNS constraint is a subtree: names left of the permitted ones verify. This pins the
        limit kafka-cert.sh documents; if OpenSSL ever changes it, update the comment."""
        work = self.dirs.new()
        for san in ('DNS:x.cirrus-kafka', 'DNS:cirrus-kafka-1.cirrus-kafka.cirrus.svc.cluster.local'):
            self.assertEqual(verify(self.ca / 'ca.pem', hand_sign(self.ca, san, work))[0], 0, san)

    def test_a_ca_for_another_namespace_does_not_issue(self):
        out = self.dirs.new()
        result = run_script('issue', self.ca, out, 'demo')
        self.assertEqual(result.returncode, 2)
        self.assertIn('does not verify', result.stderr)
        self.assertEqual(os.listdir(out), [], 'nothing is left behind')

    def test_ctrl_c_leaves_no_broker_key(self):
        """Interrupted while signing (the broker key is already in the work folder), as Ctrl-C does it:
        SIGINT to the whole process group. Nothing is left in TMPDIR and nothing in OUT_DIR."""
        real = shutil.which('openssl')
        tmp, bin_dir, out = self.dirs.new(), self.dirs.new(), self.dirs.new()
        marker = bin_dir / 'signing'
        (bin_dir / 'openssl').write_text(
            '#!/bin/sh\n'
            f'if [ "$1 $2" = "x509 -req" ]; then : > "{marker}"; exec sleep 30; fi\n'
            f'exec "{real}" "$@"\n')
        (bin_dir / 'openssl').chmod(0o755)
        for sig, status in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=sig.name):
                marker.unlink(missing_ok=True)
                process = subprocess.Popen(
                    ['sh', str(SCRIPT), 'issue', str(self.ca), str(out)], start_new_session=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env={**os.environ, **ISOLATED_GIT, 'TMPDIR': str(tmp), 'PATH': f'{bin_dir}:{os.environ["PATH"]}'})
                try:
                    for _ in range(300):
                        if marker.exists() or process.poll() is not None:
                            break
                        time.sleep(0.05)
                    self.assertTrue(marker.exists(), 'the script never reached the signing step')
                    held = [p for p in tmp.rglob('*') if p.name == 'broker.key']
                    self.assertEqual(len(held), 1, 'the broker key is in the work folder while signing')
                    os.killpg(process.pid, sig)
                    self.assertEqual(process.wait(timeout=20), status)
                finally:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                self.assertEqual(list(tmp.iterdir()), [])
                self.assertEqual(list(out.iterdir()), [])

    def test_refuses_bad_input(self):
        used = self.dirs.new()
        (used / 'x').write_text('x')
        cases = [('ca', used), ('ca',), ('issue', self.ca), ('issue', self.ca, used), ('issue', self.dirs.new(), self.dirs.new()),
                 ('bogus',), ('ca', self.dirs.new(), 'cirrus', 'extra'), ('ca', self.dirs.root / 'missing')]
        for args in cases:
            self.assertEqual(run_script(*args).returncode, 2, args)
        self.assertEqual(run_script('ca', self.dirs.new(), env={'CIRRUS_CA_DAYS': '91'}).returncode, 2)
        self.assertEqual(run_script('issue', self.ca, self.dirs.new(), env={'CIRRUS_CERT_DAYS': '31'}).returncode, 2)
        self.assertEqual(run_script('issue', self.ca, self.dirs.new(), env={'CIRRUS_CERT_DAYS': '07'}).returncode, 2)

    @unittest.skipUnless(shutil.which('git'), 'needs git')
    def test_refuses_a_directory_inside_a_git_work_tree(self):
        repo = self.dirs.new()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env={**os.environ, **ISOLATED_GIT})
        (repo / 'keys').mkdir()
        result = run_script('ca', repo / 'keys')
        self.assertEqual(result.returncode, 2)
        self.assertIn('inside a git repository', result.stderr)
        self.assertEqual(os.listdir(repo / 'keys'), [])


class ChartNames(unittest.TestCase):
    """kafka_cert_check.client_names reads what the rendered chart's clients dial."""

    def docs(self, env):
        return [{'kind': 'Deployment', 'metadata': {'name': 'cirrus-x'},
                 'spec': {'template': {'spec': {'containers': [{'name': 'x', 'env': env}]}}}}]

    def test_hosts(self):
        self.assertEqual(check.hosts('a:9092, b.c:9092'), {'a', 'b.c'})
        self.assertEqual(check.hosts('TLS://cirrus-kafka-0.cirrus-kafka.ns.svc.cluster.local:9092'),
                         {'cirrus-kafka-0.cirrus-kafka.ns.svc.cluster.local'})
        self.assertEqual(check.hosts(''), set())

    def test_client_names(self):
        docs = self.docs([{'name': 'KAFKA_BOOTSTRAP_SERVERS', 'value': 'cirrus-kafka:9092'},
                          {'name': 'BOOTSTRAP', 'value': 'other:9092'},
                          {'name': 'KAFKA_ADVERTISED_LISTENERS', 'value': 'TLS://adv:9092'},
                          {'name': 'UNRELATED', 'value': 'nope:1'}])
        self.assertEqual(check.client_names(docs), {'cirrus-kafka', 'other', 'adv'})

    def test_values_bootstrap_names_are_in_the_certificate(self):
        """Without Docker: every Kafka address in the chart defaults is one of the names."""
        values = (ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml').read_text()
        found = set(re.findall(r'(?:KAFKA_BOOTSTRAP_SERVERS|bootstrap):\s*([a-z0-9.-]+):9092', values))
        self.assertTrue(found)
        self.assertLessEqual(found, set(NAMES))
        template = (ROOT / 'infrastructure/kubernetes/charts/cirrus/templates/kafka.yaml').read_text()
        self.assertIn('$advertised := printf "%s-0.%s.%s.svc.cluster.local:9092"', template)

    def test_readme_names_match(self):
        readme = (ROOT / 'infrastructure/kubernetes/README.md').read_text()
        for name in NAMES:
            self.assertIn(f'`{name}`', readme)


if __name__ == '__main__':
    unittest.main()
