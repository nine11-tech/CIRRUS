"""S03-24 deploy kit, offline: deploy_objects.py and service_scopes.py with synthetic inputs and a
fake kubectl. The rendered chart, kubeconform and a local k3s are `make deploy-objects-check`.

Tests that build the synthetic input folder need the OpenSSL 3 command line (kafka-cert.sh,
gateway-cert.sh); the pinned Python image and the CI runner have it.
"""
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/kubernetes'))
import deploy_objects as objects_module  # noqa: E402
import service_scopes  # noqa: E402
import synthetic_inputs  # noqa: E402

sys.path.insert(0, str(ROOT))
from services.auth import keystone  # noqa: E402

VALUES = ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml'
README = ROOT / 'infrastructure/kubernetes/README.md'


def openssl3():
    if not shutil.which('openssl'):
        return False
    return subprocess.run(['openssl', 'version'], capture_output=True, text=True).stdout.startswith('OpenSSL 3')


needs_openssl = unittest.skipUnless(openssl3(), 'needs the OpenSSL 3 command line')


def readme_secrets():
    """{name: [keys]} of the README's Secret table."""
    rows = re.findall(r'^\| `(cirrus-[a-z0-9-]+)` \| `([^`]+)` \|', README.read_text(encoding='utf-8'), re.M)
    return {name: [key] for name, key in rows}


class ObjectsFromTheChart(unittest.TestCase):
    def test_secrets_equal_the_readme_table_and_the_gateway(self):
        wanted = objects_module.objects()
        stored_objects = {name: keys for (kind, name), keys in wanted.items() if kind == 'Secret'}
        expected = {**readme_secrets(), 'cirrus-gateway-tls': ['tls.crt', 'tls.key']}
        self.assertEqual(stored_objects, expected)

    def test_configmaps_are_the_documented_ca_bundles(self):
        wanted = objects_module.objects()
        configmaps = {name: keys for (kind, name), keys in wanted.items() if kind == 'ConfigMap'}
        self.assertEqual(configmaps, {'cirrus-gateway-ca': ['ca.pem'], 'cirrus-kafka-ca': ['ca.pem'],
                                      'cirrus-keystone-ca': ['ca.crt'], 'cirrus-swift-ca': ['ca.pem']})
        readme = README.read_text(encoding='utf-8')
        for name, keys in configmaps.items():
            self.assertIn(f'`{name}`', readme)

    def test_the_opt_in_ha_objects_are_not_release_objects(self):
        """S03-23 (#60): ha.* references are for the HA rehearsal only; the #61 release kit does not
        require them, and a block after ha: is still read."""
        names = {name for _, name in objects_module.objects()}
        for name in ('cirrus-postgres-replication', 'cirrus-postgres-tls', 'cirrus-postgres-ca'):
            self.assertNotIn(name, names)
            self.assertIn(name, VALUES.read_text(encoding='utf-8'))
        # The x1 release list is the same with the ha: block as with it cut off by hand (it is the
        # last top-level block of values.yaml), and that block does reference objects of its own.
        values = VALUES.read_text(encoding='utf-8')
        self.assertTrue(values.endswith('\n') and '\nha:\n' in values)
        before, block = values.split('\nha:\n', 1)
        self.assertNotRegex(block, r'(?m)^[a-z]', 'ha: must stay the last top-level block for this test')
        self.assertEqual(objects_module.objects(values), objects_module.objects(before + '\n'))
        self.assertTrue(objects_module.values_references('x:\n' + block))
        text = ('ha:\n  enabled: false\n  # c\n  postgres:\n    ref: {name: cirrus-ha-only, key: k}\n\n'
                'kafka:\n  ca: {configMap: cirrus-after, key: ca.pem}\n')
        self.assertEqual(objects_module.values_references(text), {('ConfigMap', 'cirrus-after'): {'ca.pem'}})

    def test_the_checklist_objects_of_issue_61_are_listed(self):
        """The objects @ChAoUiv04sh's checklist names on #61 for Attendance (those on dev)."""
        wanted = objects_module.objects()
        for ref in [('Secret', 'cirrus-attendance-db'), ('Secret', 'cirrus-attendance-finalizer-db'),
                    ('Secret', 'cirrus-attendance-swift'), ('Secret', 'cirrus-keystone-validation'),
                    ('Secret', 'cirrus-module-scopes'), ('Secret', 'cirrus-service-identities'),
                    ('Secret', 'cirrus-kafka-tls'), ('ConfigMap', 'cirrus-gateway-ca'),
                    ('ConfigMap', 'cirrus-keystone-ca'), ('ConfigMap', 'cirrus-swift-ca'), ('ConfigMap', 'cirrus-kafka-ca')]:
            self.assertIn(ref, wanted)

    def test_values_references_flow_block_and_comments(self):
        text = ('a:\n  X_FILE:\n    name: cirrus-one\n    key: dsn\n'
                '  Y: {configMap: cirrus-two, key: ca.pem}\n'
                '  # name: cirrus-commented\n  #   key: nope\n'
                '  logins:\n    r: {name: cirrus-three, key: dsn}\n'
                '  other:\n    name: cirrus-four\n  key: misaligned\n')
        self.assertEqual(objects_module.values_references(text), {
            ('Secret', 'cirrus-one'): {'dsn'}, ('ConfigMap', 'cirrus-two'): {'ca.pem'},
            ('Secret', 'cirrus-three'): {'dsn'}})

    def test_a_new_credential_file_in_values_is_picked_up(self):
        text = VALUES.read_text(encoding='utf-8').replace(
            '    credentialFiles:\n', '    credentialFiles:\n      NEW_FILE:\n        name: cirrus-new\n        key: new.json\n', 1)
        self.assertIn(('Secret', 'cirrus-new'), objects_module.objects(text))

    def test_role_logins_equal_the_roles_catalogue(self):
        logins = objects_module.role_logins()
        self.assertEqual(sorted(logins.values()), sorted(p.stem for p in (ROOT / 'database/roles').glob('*.sql')))
        self.assertEqual(logins['cirrus-students-db'], 'students_api')
        self.assertEqual(objects_module.postgres_database(), 'cirrus')

    def test_students_rules_are_read_from_the_service(self):
        required, forbidden = objects_module.students_dsn_rules()
        self.assertEqual(required, ('host', 'dbname', 'user', 'password'))
        self.assertIn('passfile', forbidden)
        self.assertIn('servicefile', forbidden)


class Inputs:
    """A synthetic input folder, made once per class."""

    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp(prefix='cirrus-deploy-objects-'))
        cls.pristine = cls.base / 'pristine'
        cls.pristine.mkdir(mode=0o700)
        cls.project = synthetic_inputs.make(cls.pristine)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base)

    def setUp(self):
        self.root = self.base / f'run-{self.id().rsplit(".", 1)[-1]}'
        shutil.copytree(self.pristine, self.root, symlinks=True)
        self.addCleanup(shutil.rmtree, self.root, True)

    def file(self, kind, name, key):
        return self.root / objects_module.folder_name(kind) / name / key

    def write(self, path, data):
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        path.chmod(0o600)

    def problems(self, gateway_ip=None):
        wanted = objects_module.objects()
        found = objects_module.layout(self.root, wanted)
        return found or objects_module.check_contents(self.root, wanted, 'cirrus', gateway_ip)

    def assertRefused(self, text):
        found = self.problems()
        self.assertTrue(any(text in p for p in found), f'expected "{text}" in {found}')
        return found


@needs_openssl
class Validation(Inputs, unittest.TestCase):
    def dsn(self, text, name='cirrus-students-db'):
        self.write(self.file('Secret', name, 'dsn'), text)

    def test_synthetic_inputs_pass(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(gateway_ip=synthetic_inputs.GATEWAY_IP), [])

    def test_certificates_must_outlast_the_run_window(self):
        """Synthetic lifetimes: the other CA files 2 days, the Kafka keystore and the gateway pair 7
        (the scripts' default), the Kafka and gateway CAs 30 (the scripts' default)."""
        wanted, day = objects_module.objects(), 86400
        self.assertEqual(objects_module.check_contents(self.root, wanted, 'cirrus', checkend=day), [])
        ending = lambda found: {p.split(':', 1)[0].rsplit('/', 2)[-2] for p in found  # noqa: E731
                                if 'ends before the end of the run window' in p}
        script_cas = {objects_module.KAFKA_CA, objects_module.GATEWAY_CA}
        other_cas = {name for (kind, name) in wanted if kind == 'ConfigMap'} - script_cas
        leaves = {'cirrus-kafka-tls', 'cirrus-gateway-tls'}
        for days, refused in ((3, other_cas), (8, other_cas | leaves), (31, other_cas | leaves | script_cas)):
            with self.subTest(days=days):
                found = objects_module.check_contents(self.root, wanted, 'cirrus', checkend=days * day)
                self.assertEqual(ending(found), refused, found)

    def test_run_window_end(self):
        now = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
        self.assertEqual(objects_module.run_window_seconds('2027-01-16T00:00:00Z', now), 13 * 86400 + 12 * 3600)
        self.assertEqual(objects_module.run_window_seconds('2027-01-02T14:00:00+01:00', now), 3600)
        for bad in ('2027-01-16T00:00:00', '2027-01-02T12:00:00Z', '2027-01-01T00:00:00Z', 'January 16', ''):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                objects_module.run_window_seconds(bad, now)

    def test_gateway_ip_is_checked_when_given(self):
        found = self.problems(gateway_ip='203.0.113.11')
        self.assertTrue(any('does not verify' in p for p in found), found)

    def test_dsn_rules(self):
        good = 'host=cirrus-postgres port=5432 dbname=cirrus user=students_api password=' + 'a' * 20
        cases = {
            good.replace('students_api', 'attendance_api'): 'the DSN user must be students_api',
            good.replace('a' * 20, 'a' * 15): 'the password must be 16-128',
            good.replace('a' * 20, 'a' * 129): 'the password must be 16-128',
            good.replace('a' * 20, 'a' * 19 + '!'): 'the password must be 16-128',
            good.replace('host=cirrus-postgres ', ''): 'must set host',
            good.replace('dbname=cirrus ', ''): 'must set dbname',
            good + ' passfile=/x': 'must not set passfile',
            good + ' service=x': 'must not set service',
            good + ' servicefile=/x': 'must not set servicefile',
            good.replace('cirrus-postgres', 'db.example'): 'host must be cirrus-postgres',
            good.replace('dbname=cirrus', 'dbname=other'): 'dbname must be cirrus',
            good.replace('5432', '5433'): 'port must be 5432',
            good + '\nsecond line': 'exactly one DSN line',
            "host='unterminated": 'not a PostgreSQL DSN',
            'postgresql://students_api@cirrus-postgres/cirrus': 'must name a user and a password',
        }
        for text, reason in cases.items():
            with self.subTest(reason=reason):
                self.dsn(text)
                found = self.assertRefused(reason)
                self.assertFalse(any('a' * 15 in p for p in found), 'a problem quotes the DSN')
        self.dsn(f'postgresql://students_api:{"b" * 24}@cirrus-postgres.cirrus.svc.cluster.local:5432/cirrus'
                 '?connect_timeout=5')
        self.assertEqual(self.problems(), [])
        self.dsn(f'postgresql://students_api:{"b" * 24}@cirrus-postgres/cirrus?passfile=/x')
        self.assertRefused('must not set passfile')

    def test_dsn_hostaddr_is_refused(self):
        # libpq connects to hostaddr, not host: a right host with any hostaddr would reach elsewhere.
        filler = 'h' * 24
        for text in (f'host=cirrus-postgres hostaddr=198.51.100.7 port=5432 dbname=cirrus user=students_api password={filler}',
                     f'hostaddr=198.51.100.7 host=cirrus-postgres dbname=cirrus user=students_api password={filler}',
                     f"host=cirrus-postgres hostaddr='' dbname=cirrus user=students_api password={filler}",
                     f'postgresql://students_api:{"h" * 24}@cirrus-postgres:5432/cirrus?hostaddr=198.51.100.7',
                     f'postgres://students_api:{"h" * 24}@cirrus-postgres/cirrus?connect_timeout=5&hostaddr=10.0.0.1'):
            with self.subTest(text=text.split(filler)[0]):
                self.dsn(text)
                found = self.assertRefused('must not set hostaddr')
                self.assertFalse(any(filler in p or '198.51.100.7' in p or '10.0.0.1' in p for p in found),
                                 'a problem quotes the DSN')
        self.dsn(f'host=cirrus-postgres port=5432 dbname=cirrus user=students_api password={filler}')
        self.assertEqual(self.problems(), [])

    def test_the_psycopg_parser_agrees_when_installed(self):
        try:
            import psycopg  # noqa: F401
        except ImportError:
            self.skipTest('psycopg is not installed')
        # roles.py and psycopg read this the same way; a quoted value with a space parses in both.
        self.dsn("host=cirrus-postgres dbname=cirrus user=students_api password='" + 'c' * 20 + "'")
        self.assertEqual(self.problems(), [])

    def test_postgres_superuser_password(self):
        path = self.file('Secret', 'cirrus-postgres', 'password')
        for data in (b'd' * 24 + b'\n', b'short', b'd' * 20 + b' x'):
            self.write(path, data)
            self.assertRefused('no newline')

    def test_keystone_credentials(self):
        path = self.file('Secret', 'cirrus-keystone-validation', 'credential.json')
        base = json.loads(path.read_text())
        for change in ({'auth_type': 'password'}, {'auth_url': 'http://keystone.fixture.invalid/identity/v3'},
                       {'extra': 'x'}, {synthetic_inputs.CREDENTIAL_FIELD: ''}):
            self.write(path, json.dumps({**base, **change}))
            self.assertRefused('not a Keystone v3 application credential')
        self.write(path, '{"auth_type": "a", "auth_type": "b"}')
        self.assertRefused('not a Keystone v3 application credential')

    def test_the_same_credential_twice(self):
        source = self.file('Secret', 'cirrus-attendance-swift', 'credential.json')
        self.write(self.file('Secret', 'cirrus-recognition-swift', 'credential.json'), source.read_bytes())
        found = self.assertRefused('hold the same application credential')
        self.assertTrue(any('cirrus-attendance-swift, cirrus-recognition-swift' in p for p in found))

    def test_scopes_and_identities(self):
        scopes = self.file('Secret', 'cirrus-module-scopes', 'module-scopes.json')
        identities = self.file('Secret', 'cirrus-service-identities', 'service-identities.json')
        saved = identities.read_bytes()
        data = json.loads(saved)
        user = next(iter(data))
        self.write(identities, json.dumps({**data, user: {**data[user], 'permissions': ['students.manage']}}))
        self.assertRefused('not a service identities file')
        self.write(identities, json.dumps({**data, user: {**data[user], 'modules': ['unknown-module']}}))
        self.assertRefused('not a service identities file')
        self.write(identities, saved)
        self.write(scopes, '{"m": {"project_id": "p"}}')
        self.assertRefused('not a module scopes file')

    def test_kafka_keystore(self):
        path = self.file('Secret', 'cirrus-kafka-tls', 'keystore.pem')
        text = path.read_text()
        key, cert = text[:text.index('-----BEGIN CERTIFICATE')], text[text.index('-----BEGIN CERTIFICATE'):]
        self.write(path, cert + key)
        self.assertRefused('unencrypted PKCS#8 key')
        self.write(path, key)
        self.assertRefused('unencrypted PKCS#8 key')
        traditional = subprocess.run(['openssl', 'pkey', '-traditional'], input=key, capture_output=True,
                                     text=True, check=True).stdout
        self.assertTrue(traditional.startswith('-----BEGIN EC PRIVATE KEY'))
        self.write(path, traditional + cert)
        self.assertRefused('unencrypted PKCS#8 key')
        other = self.file('Secret', 'cirrus-gateway-tls', 'tls.key').read_text()
        self.write(path, other + cert)
        self.assertRefused("not the first certificate's key")
        self.write(path, text)
        self.write(self.file('ConfigMap', 'cirrus-kafka-ca', 'ca.pem'),
                   self.file('ConfigMap', 'cirrus-swift-ca', 'ca.pem').read_bytes())
        self.assertRefused('does not verify against')

    def test_kafka_keystore_for_another_namespace(self):
        found = objects_module.check_contents(self.root, objects_module.objects(), 'demo')
        self.assertTrue(any('cirrus-kafka-tls' in p and 'does not verify' in p for p in found), found)

    def test_gateway_pair(self):
        key = self.file('Secret', 'cirrus-gateway-tls', 'tls.key')
        keystore = self.file('Secret', 'cirrus-kafka-tls', 'keystore.pem').read_text()
        self.write(key, keystore[:keystore.index('-----BEGIN CERTIFICATE')])
        self.assertRefused('is not the key of')

    def test_ca_bundles(self):
        path = self.file('ConfigMap', 'cirrus-keystone-ca', 'ca.crt')
        good = path.read_bytes()
        keystore = self.file('Secret', 'cirrus-kafka-tls', 'keystore.pem').read_text()
        self.write(path, good + keystore[:keystore.index('-----BEGIN CERTIFICATE')].encode())
        self.assertRefused('PEM certificates only')
        self.write(path, b'not a certificate\n')
        self.assertRefused('PEM certificates only')
        self.write(path, keystore[keystore.index('-----BEGIN CERTIFICATE'):])
        self.assertRefused('CA certificate')
        self.write(path, good + good)
        self.assertEqual(self.problems(), [], 'a bundle of several CAs is accepted')

    def test_wrong_key_name_for_a_ca(self):
        path = self.file('ConfigMap', 'cirrus-keystone-ca', 'ca.crt')
        path.rename(path.with_name('ca.pem'))
        found = self.problems()
        self.assertTrue(any(p.endswith('ca.crt: missing') for p in found), found)
        self.assertTrue(any('ca.pem: not a file the release uses' in p for p in found), found)

    def test_file_rules(self):
        path = self.file('Secret', 'cirrus-students-db', 'dsn')
        for mode, reason in ((0o640, 'must be mode 0600'), (0o400, 'must be mode 0600'), (0o644, 'must be mode 0600')):
            path.chmod(mode)
            self.assertRefused(reason)
        path.chmod(0o600)
        os.link(path, self.root / 'extra-link')
        self.assertRefused('must have one link')
        (self.root / 'extra-link').unlink()
        moved = self.base / f'moved-{os.getpid()}'
        path.rename(moved)
        self.addCleanup(moved.unlink, True)
        path.symlink_to(moved)
        self.assertRefused('is a symlink')
        path.unlink()
        self.assertRefused('dsn: missing')
        self.write(path, b'')
        self.assertRefused('must hold 1 to 16384 bytes')

    def test_folder_rules(self):
        folder = self.file('Secret', 'cirrus-students-db', 'dsn').parent
        folder.chmod(0o750)
        self.assertRefused('no group or other access')
        folder.chmod(0o700)
        self.root.chmod(0o755)
        self.assertRefused('no group or other access')
        self.root.chmod(0o700)
        (self.root / 'secret' / 'cirrus-unknown').mkdir(mode=0o700)
        self.assertRefused('cirrus-unknown: not a file the release uses')

    def test_problems_never_hold_a_value(self):
        values = [p.read_bytes().strip() for p in self.root.rglob('*') if p.is_file()]
        self.dsn('host=cirrus-postgres dbname=cirrus user=students_api password=' + 'z' * 15)
        self.write(self.file('Secret', 'cirrus-postgres', 'password'), b'q' * 10)
        for problem in self.problems():
            for value in values + [b'z' * 15, b'q' * 10]:
                self.assertNotIn(value.decode(errors='replace'), problem)


FAKE_KUBECTL = r'''#!/bin/sh
printf '%s\n' "$*" >> "$FAKE_LOG"
case " $* " in
  *" create "*)
    if [ -n "${FAKE_FAIL:-}" ]; then
      for a in "$@"; do case "$a" in --from-file=*) cat "${a#--from-file=*=}" >&2;; esac; done
      echo "error: bad" >&2; exit 1
    fi
    echo '{"kind": "Object", "from": "create"}' ;;
  *" apply "*) cat >> "$FAKE_STDIN"; echo "object applied (server-side)" ;;
esac
'''


@needs_openssl
class Apply(Inputs, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.bin = self.base / f'bin-{self.id().rsplit(".", 1)[-1]}'
        self.bin.mkdir()
        self.addCleanup(shutil.rmtree, self.bin, True)
        (self.bin / 'kubectl').write_text(FAKE_KUBECTL)
        (self.bin / 'kubectl').chmod(0o755)
        self.log, self.stdin = self.bin / 'argv.log', self.bin / 'stdin.log'
        self.window, self.no_window = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), False
        self.no_gateway = False

    def main(self, *args, env=None):
        out, err = io.StringIO(), io.StringIO()
        environment = {'FAKE_LOG': str(self.log), 'FAKE_STDIN': str(self.stdin), **(env or {})}
        with mock.patch.dict(os.environ, environment), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = objects_module.main([str(self.root), *args] + (
                    [] if '--valid-until' in args or self.no_window else ['--valid-until', self.window]) + (
                    ['--gateway-ip', synthetic_inputs.GATEWAY_IP]
                    if '--apply' in args and '--gateway-ip' not in args and not self.no_gateway else []))
            except SystemExit as exit_:
                status = exit_.code
        return status, out.getvalue(), err.getvalue()

    def values(self):
        found = []
        for path in self.root.rglob('*'):
            if path.is_file():
                data = path.read_bytes().strip()
                found += [data, base64.b64encode(data)]
                found += [line.strip() for line in data.splitlines() if len(line.strip()) >= 12 and b'-----' not in line]
        return [v for v in found if len(v) >= 12]

    def test_the_run_window_end_is_required(self):
        self.no_window = True
        status, _, err = self.main()
        self.assertEqual(status, 2)
        self.assertIn('--valid-until is required', err)
        for bad in ('2027-01-16T00:00:00', '2000-01-01T00:00:00Z'):
            with self.subTest(bad=bad):
                status, _, err = self.main('--valid-until', bad)
                self.assertEqual(status, 2)
                self.assertIn(f'--valid-until {bad}:', err)
        self.assertFalse(self.log.exists())

    def test_a_certificate_ending_in_the_window_creates_nothing(self):
        later = (datetime.now(timezone.utc) + timedelta(days=8)).isoformat()
        status, _, err = self.main('--apply', '--context', 'x', '--kubectl', str(self.bin / 'kubectl'),
                                   '--valid-until', later)
        self.assertEqual(status, 1)
        self.assertIn('nothing was created', err)
        self.assertIn('cirrus-kafka-tls/keystore.pem: a certificate ends before the end of the run window', err)
        self.assertFalse(self.log.exists(), 'kubectl ran although a certificate ends in the window')

    def test_apply_needs_a_context(self):
        status, _, err = self.main('--apply', '--kubectl', str(self.bin / 'kubectl'))
        self.assertEqual(status, 2)
        self.assertIn('--apply needs --context', err)

    def test_apply_needs_the_gateway_ip(self):
        kubectl = ('--kubectl', str(self.bin / 'kubectl'))
        self.no_gateway = True
        status, _, err = self.main('--apply', '--context', 'x', *kubectl)
        self.assertEqual(status, 2)
        self.assertIn('--apply needs --gateway-ip', err)
        for bad in ('', 'gateway.example', '203.0.113.300', '203.0.113.10/32'):
            with self.subTest(bad=bad):
                status, _, err = self.main('--apply', '--context', 'x', *kubectl, '--gateway-ip', bad)
                self.assertEqual(status, 2)
                self.assertIn('literal IPv4 or IPv6' if bad else '--apply needs --gateway-ip', err)
        status, _, err = self.main('--gateway-ip', 'gateway.example')
        self.assertEqual(status, 2, 'the dry run checks the address too')
        self.assertFalse(self.log.exists(), 'kubectl ran without a valid gateway IP')

    def test_apply_refuses_a_gateway_pair_for_another_ip(self):
        status, _, err = self.main('--apply', '--context', 'x', '--kubectl', str(self.bin / 'kubectl'),
                                   '--gateway-ip', '203.0.113.11')
        self.assertEqual(status, 1)
        self.assertIn('nothing was created', err)
        self.assertIn('does not verify', err)
        self.assertFalse(self.log.exists(), 'kubectl ran although the gateway pair is for another IP')
        status, _, err = self.main('--apply', '--context', 'x', '--kubectl', str(self.bin / 'kubectl'),
                                   '--gateway-ip', synthetic_inputs.GATEWAY_IP)
        self.assertEqual(status, 0, err)

    def test_apply_passes_paths_never_values(self):
        status, out, err = self.main('--apply', '--context', 'cirrus-devstack', '--kubectl', str(self.bin / 'kubectl'))
        self.assertEqual(status, 0, err)
        argv = self.log.read_bytes()
        for value in self.values():
            self.assertNotIn(value, argv)
            self.assertNotIn(value.decode(errors='replace'), out + err)
        lines = argv.decode().splitlines()
        wanted = objects_module.objects()
        self.assertEqual(len(lines), 2 * len(wanted))
        self.assertTrue(all(line.startswith('--context cirrus-devstack ') for line in lines))
        applies = [line for line in lines if ' apply ' in f' {line} ']
        self.assertTrue(all('--server-side --field-manager cirrus-deploy-objects -n cirrus -f -' in line for line in applies))
        self.assertIn('create secret tls cirrus-gateway-tls -n cirrus --cert=', argv.decode())
        self.assertIn('create secret generic cirrus-students-db -n cirrus --from-file=dsn=', argv.decode())
        self.assertIn('create configmap cirrus-keystone-ca -n cirrus --from-file=ca.crt=', argv.decode())
        self.assertEqual(self.stdin.read_text().count('"from": "create"'), len(wanted))

    def test_kubectl_errors_are_shown_without_values(self):
        status, out, err = self.main('--apply', '--context', 'x', '--kubectl', str(self.bin / 'kubectl'),
                                     env={'FAKE_FAIL': '1'})
        self.assertEqual(status, 1)
        self.assertIn('error: bad', err)
        self.assertIn('removed', err)
        for value in self.values():
            self.assertNotIn(value.decode(errors='replace'), err)

    def test_nothing_runs_when_a_check_fails(self):
        self.file('Secret', 'cirrus-students-db', 'dsn').chmod(0o644)
        status, _, err = self.main('--apply', '--context', 'x', '--kubectl', str(self.bin / 'kubectl'))
        self.assertEqual(status, 1)
        self.assertIn('nothing was created', err)
        self.assertFalse(self.log.exists(), 'kubectl ran although a check failed')

    def test_dry_run_prints_objects_without_values(self):
        status, out, err = self.main()
        self.assertEqual(status, 0, err)
        docs = [json.loads(block.split('\n', 1)[1]) for block in out.split('---\n')[1:]]
        self.assertEqual({(d['kind'], d['metadata']['name']) for d in docs}, set(objects_module.objects()))
        self.assertTrue(all(set(d['data'].values()) == {''} for d in docs))
        self.assertTrue(all(d['metadata']['namespace'] == 'cirrus' for d in docs))
        self.assertEqual(next(d for d in docs if d['metadata']['name'] == 'cirrus-gateway-tls')['type'], 'kubernetes.io/tls')
        for value in self.values():
            self.assertNotIn(value.decode(errors='replace'), out + err)
        self.assertFalse(self.log.exists(), 'the dry run called kubectl')

    def test_list(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(objects_module.main(['--list']), 0)
        self.assertIn('Secret cirrus-kafka-tls: keystore.pem', out.getvalue())


class ServiceScopes(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='cirrus-scopes-'))
        self.addCleanup(shutil.rmtree, self.base)
        self.project = 'p' * 32
        self.ids = synthetic_inputs.ids(self.project)

    def run_with(self, ids, students_project=None):
        (self.base / 'ids.json').write_text(json.dumps(ids) if not isinstance(ids, str) else ids)
        out = self.base / f'out{len(list(self.base.iterdir()))}'
        out.mkdir()
        env = {} if shutil.which('git') else {'CIRRUS_CERT_NO_GIT': '1'}
        with mock.patch.dict(os.environ, env):
            return out, service_scopes.run(self.base / 'ids.json', out, students_project)

    def test_writes_files_the_services_read(self):
        out, counts = self.run_with(self.ids, students_project=self.project)
        self.assertEqual(counts, (2, 2))
        self.assertEqual(sorted(os.listdir(out)), ['module-scopes.json', 'service-identities.json'])
        for name in os.listdir(out):
            self.assertEqual(os.stat(out / name).st_mode & 0o777, 0o600)
        identities = json.loads((out / 'service-identities.json').read_text())
        attendance = identities[self.ids['services']['attendance']['user_id']]
        recognition = identities[self.ids['services']['recognition']['user_id']]
        self.assertEqual(sorted(attendance['permissions']), ['recognition.read', 'students.roster.read'])
        self.assertEqual(recognition['permissions'], ['attendance.read'])
        self.assertEqual(attendance['modules'], ['synthetic-module-a', 'synthetic-module-b'])

    @needs_openssl
    def test_each_service_validator_grants_exactly_the_agreed_rights(self):
        """The factories the services run (Students, Attendance, Recognition) read the files."""
        out, _ = self.run_with(self.ids)
        ca = self.base / 'ca'
        ca.mkdir()
        subprocess.run(['openssl', 'req', '-x509', '-new', '-noenc', '-newkey', 'ec', '-pkeyopt',
                        'ec_paramgen_curve:P-256', '-days', '1', '-subj', '/CN=test CA', '-keyout', str(ca / 'k'),
                        '-out', str(ca / 'ca.pem')], check=True, capture_output=True)
        credential = ca / 'credential.json'
        credential.write_text(json.dumps({'auth_type': 'v3applicationcredential',
                                          'auth_url': 'https://keystone.fixture.invalid/identity/v3',
                                          'application_credential_id': 'i' * 32,
                                          synthetic_inputs.CREDENTIAL_FIELD: 's' * 32}))
        credential.chmod(0o600)
        env = {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': str(credential), 'CIRRUS_KEYSTONE_CA_FILE': str(ca / 'ca.pem'),
               'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': 'v' * 32,
               'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': str(out / 'module-scopes.json'),
               'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': str(out / 'service-identities.json')}
        attendance = self.ids['services']['attendance']['user_id']
        recognition = self.ids['services']['recognition']['user_id']
        expected = {
            'students_validator': {attendance: {'students.roster.read'}, recognition: set()},
            'recognition_validator': {attendance: {'recognition.read'}, recognition: set()},
            'live_attendance_validator': {attendance: set(), recognition: {'attendance.read'}},
        }
        with mock.patch.dict(os.environ, env):
            for factory, users in expected.items():
                validator = getattr(keystone, factory)()
                for user, rights in users.items():
                    identity = validator._service_identity(user, self.project, frozenset({'worker'}))
                    granted = set().union(*identity.module_permissions.values()) if identity.module_permissions else set()
                    self.assertEqual(granted, rights, f'{factory} {user}')
            self.assertFalse(keystone.auth_validator().service_map, 'Auth reads no service map')

    def test_refusals(self):
        services = self.ids['services']
        cases = [
            ({**self.ids, 'extra': {}}, 'exactly "modules" and "services"'),
            ({**self.ids, 'modules': {}}, 'at least one module'),
            ({**self.ids, 'modules': {'m': {'project_id': self.project}}}, 'exactly project_id and required_role'),
            ({**self.ids, 'modules': {'bad module': {'project_id': self.project, 'required_role': 'r'}}}, 'a module name'),
            ({**self.ids, 'services': {'attendance': services['attendance']}}, 'exactly attendance, recognition'),
            ({**self.ids, 'services': {**services, 'recognition': {**services['recognition'], 'permissions': ['x']}}},
             'may hold modules'),
            ({**self.ids, 'services': {**services, 'recognition': {**services['recognition'], 'project_id': 'q' * 32}}},
             'modules must be a non-empty list'),
            ({**self.ids, 'services': {**services, 'recognition': {**services['recognition'], 'modules': ['nope']}}},
             'modules must be a non-empty list'),
            ({**self.ids, 'services': {**services, 'recognition': services['attendance']}}, 'different Keystone users'),
            ('{"modules": {}, "modules": {}}', 'repeated fields'),
        ]
        for ids, reason in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(service_scopes.Refused) as caught:
                    self.run_with(ids)
                self.assertIn(reason, str(caught.exception))
        with self.assertRaises(service_scopes.Refused) as caught:
            self.run_with(self.ids, students_project='o' * 32)
        self.assertIn('no module belongs to the Students project', str(caught.exception))
        last = sorted(p for p in self.base.iterdir() if p.name.startswith('out'))[-1]
        self.assertEqual(os.listdir(last), [], 'a refused run leaves OUT_DIR empty')

    def test_refuses_a_used_or_tracked_folder(self):
        used = self.base / 'used'
        used.mkdir()
        (used / 'x').write_text('x')
        (self.base / 'ids.json').write_text(json.dumps(self.ids))
        with self.assertRaises(service_scopes.Refused):
            service_scopes.run(self.base / 'ids.json', used)
        if shutil.which('git'):
            repo = self.base / 'repo'
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            (repo / 'out').mkdir()
            with self.assertRaises(service_scopes.Refused) as caught:
                service_scopes.run(self.base / 'ids.json', repo / 'out')
            self.assertIn('inside a git repository', str(caught.exception))

    def test_the_rights_are_the_agreed_ones(self):
        self.assertEqual(service_scopes.RIGHTS, {'attendance': ('students.roster.read', 'recognition.read'),
                                                 'recognition': ('attendance.read',)})
        self.assertLessEqual({r for rights in service_scopes.RIGHTS.values() for r in rights},
                             keystone.SERVICE_PERMISSIONS)


if __name__ == '__main__':
    unittest.main()
