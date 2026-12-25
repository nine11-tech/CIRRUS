"""S03-17 gateway certificate, offline: the issuing script, the TLSStore validation, the probe
cases against local TLS servers on 127.0.0.1, and the live check's orchestration (no Docker).

The live check (pinned Traefik with the default TLSStore) is `make gateway-tls-check`.
Tests that issue certificates need the OpenSSL 3 command line (the pinned Python image and
the CI runner have it).
"""
import contextlib
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = ROOT / 'infrastructure/kubernetes/gateway'
SCRIPT = ROOT / 'scripts/tls/gateway-cert.sh'
sys.path.insert(0, str(ROOT / 'scripts/tls'))
import tls_probe  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(f'gateway_tls_{name}', ROOT / f'scripts/gateway/{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


manifests, cases_module, orchestrator = load('manifests'), load('tls_cases'), load('gateway_tls_check')
IP, NAME = '127.0.0.1', 'localhost'  # NAME: resolves to IP, in no valid certificate


def openssl3():
    if not shutil.which('openssl'):
        return False
    return subprocess.run(['openssl', 'version'], capture_output=True, text=True).stdout.startswith('OpenSSL 3')


needs_openssl = unittest.skipUnless(openssl3(), 'needs the OpenSSL 3 command line')


def run_script(*args, env=None):
    return subprocess.run(['sh', str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                          env={**os.environ, **(env or {})})


def x509(path, *options):
    return subprocess.run(['openssl', 'x509', '-in', str(path), '-noout', *options], capture_output=True,
                          text=True, check=True).stdout


def verify(ca_pem, crt, *options):
    """openssl verify as a TLS client would (strict, serverAuth): (exit status, output)."""
    result = subprocess.run(['openssl', 'verify', '-x509_strict', '-purpose', 'sslserver', '-CAfile', str(ca_pem),
                             *options, str(crt)], capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr


def hand_sign(ca_dir, san, out_dir, cn='forged'):
    """A leaf signed with the CA key directly, outside gateway-cert.sh and its checks."""
    subprocess.run(['openssl', 'req', '-new', '-noenc', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                    '-subj', f'/CN={cn}', '-keyout', str(out_dir / 'tls.key'), '-out', str(out_dir / 'tls.csr')],
                   capture_output=True, check=True)
    (out_dir / 'tls.ext').write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
                                     f'extendedKeyUsage=serverAuth\nsubjectAltName={san}\n')
    subprocess.run(['openssl', 'x509', '-req', '-in', str(out_dir / 'tls.csr'), '-CA', str(ca_dir / 'ca.pem'),
                    '-CAkey', str(ca_dir / 'ca.key'), '-sha256', '-days', '1', '-extfile', str(out_dir / 'tls.ext'),
                    '-out', str(out_dir / 'tls.crt')], capture_output=True, check=True)
    return out_dir / 'tls.crt'


def make_ca_by_hand(ca_dir, name_constraints):
    """A CA with the script's extensions but the given nameConstraints (for mutants)."""
    subprocess.run(['openssl', 'req', '-x509', '-new', '-noenc', '-newkey', 'ec', '-pkeyopt',
                    'ec_paramgen_curve:P-256', '-days', '1', '-subj', '/CN=mutant',
                    '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
                    '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
                    '-addext', f'nameConstraints={name_constraints}',
                    '-keyout', str(ca_dir / 'ca.key'), '-out', str(ca_dir / 'ca.pem')], capture_output=True, check=True)
    return ca_dir


class Dirs:
    """Fresh empty directories under one temporary root, outside any git work tree."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix='cirrus-gwcert-'))
        self.count = 0

    def new(self):
        self.count += 1
        path = self.root / f'd{self.count}'
        path.mkdir()
        return path

    def close(self):
        shutil.rmtree(self.root)


@needs_openssl
class GatewayCertScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dirs = Dirs()
        cls.ca = cls.dirs.new()
        result = run_script('ca', cls.ca, f'IP:{IP}')
        if result.returncode:
            raise RuntimeError(result.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.dirs.close()

    def issue(self, *sans, ca=None, env=None):
        out = self.dirs.new()
        return run_script('issue', ca or self.ca, out, *sans, env=env), out

    def test_ca_files_modes_and_extensions(self):
        self.assertEqual(sorted(p.name for p in self.ca.iterdir()), ['ca.key', 'ca.pem'])
        self.assertEqual(self.ca.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.ca / 'ca.key').stat().st_mode & 0o777, 0o600)
        # -ext prints the same text on OpenSSL 1.1.1 and 3.x; the subject is read in RFC 2253 form.
        ext = x509(self.ca / 'ca.pem', '-ext', 'basicConstraints,keyUsage,extendedKeyUsage,nameConstraints')
        self.assertRegex(ext, r'Basic Constraints: critical\n\s+CA:TRUE, pathlen:0\n')
        self.assertRegex(ext, r'Key Usage: critical\n\s+Certificate Sign, CRL Sign\n')
        self.assertRegex(ext, r'Extended Key Usage: ?\n\s+TLS Web Server Authentication\n')
        # IP-only: the one address with a full mask, and no DNS name (permitted, then excluded).
        self.assertRegex(ext, r'Name Constraints: critical\n\s+Permitted:\n\s+IP:127\.0\.0\.1/255\.255\.255\.255\n'
                              r'\s+DNS:invalid\n\s+Excluded:\n\s+DNS:invalid\n')
        self.assertIn('NIST CURVE: P-256', x509(self.ca / 'ca.pem', '-text'))

    def test_issues_the_ip_certificate(self):
        result, out = self.issue(f'IP:{IP}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['tls.crt', 'tls.key'])
        self.assertEqual((out / 'tls.key').stat().st_mode & 0o777, 0o600)
        self.assertEqual(x509(out / 'tls.crt', '-ext', 'subjectAltName').splitlines()[1].strip(), f'IP Address:{IP}')
        ext = x509(out / 'tls.crt', '-ext', 'basicConstraints,keyUsage,extendedKeyUsage')
        self.assertRegex(ext, r'Basic Constraints: critical\n\s+CA:FALSE\n')
        self.assertRegex(ext, r'(?<!Extended )Key Usage: critical\n\s+Digital Signature\n')
        self.assertRegex(ext, r'Extended Key Usage: ?\n\s+TLS Web Server Authentication\n')
        text = x509(out / 'tls.crt', '-text')
        self.assertIn('NIST CURVE: P-256', text)
        self.assertIn('ecdsa-with-SHA256', text)
        # The default subject format depends on the OpenSSL version ("O=CIRRUS, CN=..." on
        # 3.5, "O = CIRRUS, CN = ..." on 1.1.1 and the hosted runner); RFC 2253 does not.
        self.assertEqual(x509(out / 'tls.crt', '-subject', '-nameopt', 'RFC2253').strip(),
                         'subject=CN=CIRRUS gateway,O=CIRRUS')
        self.assertEqual(verify(self.ca / 'ca.pem', out / 'tls.crt', '-verify_ip', IP)[0], 0)
        self.assertEqual(verify(self.ca / 'ca.pem', out / 'tls.crt', '-verify_ip', '127.0.0.2')[0], 2)
        self.assertEqual(verify(self.ca / 'ca.pem', out / 'tls.crt', '-verify_hostname', 'localhost')[0], 2)

    def test_dns_arguments_are_refused(self):
        for sans in (['DNS:localhost'], [f'IP:{IP}', 'DNS:gateway.example'], ['DNS:x.gateway.example']):
            with self.subTest(sans=sans):
                ca = self.dirs.new()
                result = run_script('ca', ca, *sans)
                self.assertEqual(result.returncode, 2)
                self.assertIn('IP-only', result.stderr)
                self.assertEqual(list(ca.iterdir()), [])
                result, out = self.issue(*sans)
                self.assertEqual(result.returncode, 2)
                self.assertIn('IP-only', result.stderr)
                self.assertEqual(list(out.iterdir()), [])

    def test_ca_refuses_another_address(self):
        for sans in (['IP:127.0.0.2'], ['IP:127.0.0.0'], ['IP:127.0.0.255'], ['IP:::1'],
                     [f'IP:{IP}', 'IP:127.0.0.2']):
            with self.subTest(sans=sans):
                result, out = self.issue(*sans)
                self.assertEqual(result.returncode, 2)
                self.assertRegex(result.stderr, r'(?i)permitted subtree violation')
                self.assertEqual(list(out.iterdir()), [], 'a refused certificate must not be left behind')

    def test_a_certificate_signed_by_hand_outside_the_constraints_does_not_verify(self):
        """The CA key used directly with openssl, past every check of the script."""
        for san, cn in (('DNS:evil.example', 'forged'), ('DNS:localhost', 'forged'), ('DNS:x.invalid', 'forged'),
                        ('DNS:invalid', 'forged'), (f'IP:{IP},DNS:x.localhost', 'forged'),
                        ('IP:127.0.0.2', 'forged'), ('IP:::1', 'forged'), ('IP:::ffff:127.0.0.1', 'forged'),
                        (f'IP:{IP}', 'evil.example')):
            with self.subTest(san=san, cn=cn):
                crt = hand_sign(self.ca, san, self.dirs.new(), cn=cn)
                code, output = verify(self.ca / 'ca.pem', crt)
                self.assertEqual(code, 2, output)
                # 47: outside every permitted subtree; 48: under invalid., permitted and excluded.
                self.assertRegex(output, r'(?i)error (47 .*permitted|48 .*excluded) subtree violation')
        crt = hand_sign(self.ca, f'IP:{IP}', self.dirs.new())  # the control: inside the constraints
        self.assertEqual(verify(self.ca / 'ca.pem', crt, '-verify_ip', IP)[0], 0)

    def test_why_dns_names_are_excluded_and_not_only_left_out(self):
        """Mutant CAs, made by hand: with no DNS entry every DNS name is permitted, and with only
        the permitted placeholder every name under invalid. is. A DNS constraint is a subtree
        (RFC 5280 4.2.1.10): a CA for gateway.example also signs x.gateway.example."""
        for constraint, san in ((f'permitted;IP:{IP}/255.255.255.255', 'DNS:evil.example'),
                                (f'permitted;IP:{IP}/255.255.255.255,permitted;DNS:invalid', 'DNS:x.invalid'),
                                ('permitted;DNS:gateway.example,permitted;IP:0.0.0.0/255.255.255.255',
                                 'DNS:x.gateway.example')):
            with self.subTest(constraint=constraint):
                ca = make_ca_by_hand(self.dirs.new(), f'critical,{constraint}')
                crt = hand_sign(ca, san, self.dirs.new())
                self.assertEqual(verify(ca / 'ca.pem', crt)[0], 0, f'the mutant CA was expected to sign {san}')

    def test_ip_masks_are_exact(self):
        """/32 and /128: the one address, not its neighbours."""
        for address, others, mask in (
                ('192.0.2.10', ('192.0.2.11', '192.0.2.9', '192.0.2.0'), '255.255.255.255'),
                ('2001:db8::5', ('2001:db8::4', '2001:db8::6', '2001:db8::'),
                 'FFFF:FFFF:FFFF:FFFF:FFFF:FFFF:FFFF:FFFF')):
            with self.subTest(address=address):
                ca = self.dirs.new()
                self.assertEqual(run_script('ca', ca, f'IP:{address}').returncode, 0)
                self.assertRegex(x509(ca / 'ca.pem', '-ext', 'nameConstraints'), rf'(?i)/{mask}\n')
                result, out = self.issue(f'IP:{address}', ca=ca)
                self.assertEqual(result.returncode, 0, result.stderr)
                for other in others:
                    self.assertEqual(self.issue(f'IP:{other}', ca=ca)[0].returncode, 2, other)
                    self.assertEqual(verify(ca / 'ca.pem', hand_sign(ca, f'IP:{other}', self.dirs.new()))[0], 2, other)
        self.assertIn('IP Address:2001:DB8:0:0:0:0:0:5', x509(out / 'tls.crt', '-ext', 'subjectAltName'))

    def test_lifetimes_default_and_bounds(self):
        def days(path):
            out = subprocess.run(['openssl', 'x509', '-in', str(path), '-noout', '-checkend', str(7 * 86400 - 3600)],
                                 capture_output=True, text=True)
            late = subprocess.run(['openssl', 'x509', '-in', str(path), '-noout', '-checkend', str(7 * 86400 + 3600)],
                                  capture_output=True, text=True)
            return out.returncode, late.returncode
        result, out = self.issue(f'IP:{IP}')
        self.assertEqual(days(out / 'tls.crt'), (0, 1))  # valid for 7 days, not 7 days + 1 hour
        result, out = self.issue(f'IP:{IP}', env={'CIRRUS_CERT_DAYS': '1'})
        self.assertEqual(result.returncode, 0, result.stderr)
        for bad in ('31', '0', '07', 'x'):
            result, out = self.issue(f'IP:{IP}', env={'CIRRUS_CERT_DAYS': bad})
            self.assertEqual(result.returncode, 2, bad)
            self.assertEqual(list(out.iterdir()), [])
        result = run_script('ca', self.dirs.new(), f'IP:{IP}', env={'CIRRUS_CA_DAYS': '91'})
        self.assertEqual(result.returncode, 2)

    def test_refuses_bad_input(self):
        for sans in (['IP:300.1.1.1'], ['IP:1.2.3'], ['IP:01.2.3.4'], ['IP:1.2.3.4.5'], ['example.org'],
                     ['URI:https://x'], ['email:a@b.c'], [f'IP:{IP}', f'IP:{IP}'], ['IP:::1', 'IP:::1'],
                     ['IP:::1:::2'], ['IP:2001:db8::g'], []):
            with self.subTest(sans=sans):
                ca = self.dirs.new()
                result = run_script('ca', ca, *sans)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(list(ca.iterdir()), [])
        busy = self.dirs.new()
        (busy / 'x').write_text('')
        self.assertEqual(run_script('ca', busy, f'IP:{IP}').returncode, 2)
        self.assertEqual(run_script('issue', self.dirs.new(), self.dirs.new(), f'IP:{IP}').returncode, 2)  # no CA
        self.assertEqual(run_script('sign', self.ca).returncode, 2)


ISOLATED_GIT = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}  # no safe.directory = "*"


@needs_openssl
class GitGuard(unittest.TestCase):
    """The CA key must never land in a clone: only git's "not a git repository" counts as outside."""

    def setUp(self):
        self.dirs = Dirs()
        self.addCleanup(self.dirs.close)

    def make_ca(self, directory, env=None):
        result = run_script('ca', directory, f'IP:{IP}', env={**ISOLATED_GIT, **(env or {})})
        return result

    def stub_bin(self, git_script=None):
        """A PATH with the tools the script needs and, optionally, a fake git."""
        bin_dir = self.dirs.new()
        for tool in ('openssl', 'ls', 'chmod', 'rm', 'tr', 'grep', 'cat'):
            if shutil.which(tool):
                os.symlink(shutil.which(tool), bin_dir / tool)
        if git_script is not None:
            (bin_dir / 'git').write_text('#!/bin/sh\n' + git_script)
            (bin_dir / 'git').chmod(0o755)
        return str(bin_dir)

    def run_with_path(self, directory, path, env=None):
        return subprocess.run([shutil.which('sh'), str(SCRIPT), 'ca', str(directory), f'IP:{IP}'],
                              capture_output=True, text=True, env={**os.environ, 'PATH': path, **(env or {})})

    @unittest.skipUnless(shutil.which('git'), 'needs git')
    def test_plain_directory_is_accepted(self):
        result = self.make_ca(self.dirs.new())
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('git'), 'needs git')
    def test_inside_a_work_tree_or_git_directory_is_refused(self):
        repo = self.dirs.new()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env={**os.environ, **ISOLATED_GIT})
        for target in (repo / 'ca', repo / 'deep/er/ca', repo / '.git/ca'):
            with self.subTest(target=target):
                target.mkdir(parents=True)
                result = self.make_ca(target)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('inside a git repository', result.stderr)
                self.assertEqual(list(target.iterdir()), [])

    def test_dubious_ownership_is_refused(self):
        """What git prints for a clone owned by another user (see the root test below)."""
        path = self.stub_bin('echo "fatal: detected dubious ownership in repository at \'/srv/x\'" >&2; exit 128')
        target = self.dirs.new()
        result = self.run_with_path(target, path)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('dubious ownership', result.stderr)
        self.assertEqual(list(target.iterdir()), [])

    def test_only_not_a_git_repository_counts_as_outside(self):
        outside = 'echo "fatal: not a git repository (or any of the parent directories): .git" >&2; exit 128'
        self.assertEqual(self.run_with_path(self.dirs.new(), self.stub_bin(outside)).returncode, 0)
        for answer in ('exit 1', 'echo "fatal: unsafe repository" >&2; exit 128', 'echo false; exit 0'):
            with self.subTest(answer=answer):
                self.assertEqual(self.run_with_path(self.dirs.new(), self.stub_bin(answer)).returncode, 2)

    def test_git_missing_is_refused_unless_waived(self):
        path = self.stub_bin()
        result = self.run_with_path(self.dirs.new(), path)
        self.assertEqual(result.returncode, 2)
        self.assertIn('git is not installed', result.stderr)
        waived = self.run_with_path(self.dirs.new(), path, env={'CIRRUS_CERT_NO_GIT': '1'})
        self.assertEqual(waived.returncode, 0, waived.stderr)

    @unittest.skipUnless(shutil.which('git') and hasattr(os, 'geteuid') and os.geteuid() == 0,
                         'needs git and root (a clone owned by another uid)')
    def test_root_in_a_clone_owned_by_another_user_is_refused(self):
        repo = self.dirs.new()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env={**os.environ, **ISOLATED_GIT})
        target = repo / 'ca'
        target.mkdir()
        for path in (repo, *repo.rglob('*')):
            os.lchown(path, 4242, 4242)
        os.chown(target, 0, 0)  # the CA directory itself is root's, the clone is not
        result = self.make_ca(target, env={'HOME': str(self.dirs.new())})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('dubious ownership', result.stderr)
        self.assertEqual(list(target.iterdir()), [])


def store_problems(docs):
    return manifests.tlsstore_problems(docs)


STORE = manifests.load('tlsstore.yaml')


class TLSStoreValidation(unittest.TestCase):
    def assertRejected(self, found, needle):
        self.assertTrue(found, 'mutation was not rejected')
        self.assertTrue(any(needle in p for p in found), found)

    def test_current_files_pass(self):
        self.assertEqual(manifests.problems(), [])
        self.assertEqual(store_problems(STORE), [])
        self.assertEqual(STORE, [manifests.expected_tlsstore()])

    def test_store_missing_renamed_or_without_the_secret(self):
        self.assertRejected(store_problems([]), 'self-signed default')
        renamed = deepcopy(STORE)
        renamed[0]['metadata']['name'] = 'cirrus'
        self.assertRejected(store_problems(renamed), 'ignored by Traefik')
        for change in ({}, {'secretName': ''}, {'secretName': 'other-tls'}, None):
            store = deepcopy(STORE)
            if change is None:
                del store[0]['spec']['defaultCertificate']
            else:
                store[0]['spec']['defaultCertificate'] = change
            self.assertRejected(store_problems(store), 'secretName')
        extra = deepcopy(STORE)
        extra[0]['spec']['certificates'] = [{'secretName': 'other-tls'}]
        self.assertRejected(store_problems(extra), 'certificates')
        other_ns = deepcopy(STORE)
        other_ns[0]['metadata']['namespace'] = 'kube-system'
        self.assertRejected(store_problems(other_ns), 'namespace')
        self.assertRejected(store_problems(STORE + STORE), 'exactly one TLSStore')

    def test_store_file_missing_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / 'gateway'
            shutil.copytree(GATEWAY, copy)
            (copy / 'tlsstore.yaml').unlink()
            with mock.patch.object(manifests, 'GATEWAY', copy):
                found = manifests.problems()
        self.assertRejected(found, 'tlsstore.yaml')

    def test_insecure_skip_verify_anywhere(self):
        for value in (True, False):
            found = manifests.insecure_problems({'tlsstore.yaml': [{'spec': {'insecureSkipVerify': value}}]})
            self.assertRejected(found, 'insecureSkipVerify')
        store = tomllib.loads((GATEWAY / 'check-tls/store.toml').read_text())
        store['serversTransport'] = {'insecureSkipVerify': True}
        self.assertRejected(manifests.insecure_problems({'check-tls/store.toml': store}), 'check-tls/store.toml')
        self.assertEqual(manifests.insecure_problems({'tlsstore.yaml': STORE}), [])

    def test_committed_secret_or_pem_data(self):
        committed = [{'apiVersion': 'v1', 'kind': 'Secret', 'type': 'kubernetes.io/tls',
                   'metadata': {'name': 'cirrus-gateway-tls'}}]
        self.assertRejected(manifests.committed_secret_problems({"tlsstore.yaml": committed}), 'Secret object')
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / 'gateway'
            shutil.copytree(GATEWAY, copy)
            (copy / 'check-tls/tls.crt').write_text('-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n')
            with mock.patch.object(manifests, 'GATEWAY', copy):
                self.assertRejected(manifests.committed_secret_problems({}), 'PEM data')

    def test_check_config_plain_http_entry_point_or_route_without_tls(self):
        static = tomllib.loads((GATEWAY / 'check-tls/traefik.toml').read_text())
        routes = tomllib.loads((GATEWAY / 'check-tls/routes.toml').read_text())
        store = tomllib.loads((GATEWAY / 'check-tls/store.toml').read_text())
        self.assertEqual(manifests.check_tls_problems(static, routes, store), [])
        web = deepcopy(static)
        web['entryPoints']['web'] = {'address': ':80'}
        self.assertRejected(manifests.check_tls_problems(web, routes, store), 'entryPoints.web')
        plain = deepcopy(routes)
        del plain['http']['routers']['all']['tls']
        self.assertRejected(manifests.check_tls_problems(static, plain, store), 'tls')
        self.assertRejected(manifests.check_tls_problems(static, routes, {}), 'tls')
        # The live check's listen-80 mutant appends exactly this and must differ from the pinned file.
        mutant = tomllib.loads((GATEWAY / 'check-tls/traefik.toml').read_text() + orchestrator.LISTEN_80)
        self.assertRejected(manifests.check_tls_problems(mutant, routes, store), 'entryPoints.web')

    def test_k3s_traefik_does_not_publish_port_80(self):
        helm = manifests.load('traefik-config.yaml')
        values = json.loads(helm[0]['spec']['valuesContent'])
        self.assertEqual(values['ports'], {'web': {'expose': {'default': False}}})
        self.assertEqual(manifests.helm_problems(helm), [])

        def with_ports(ports):
            changed = deepcopy(helm)
            mutated = dict(values)
            if ports is None:
                mutated.pop('ports')
            else:
                mutated['ports'] = ports
            changed[0]['spec']['valuesContent'] = json.dumps(mutated)
            return manifests.helm_problems(changed)
        for ports in (None, {}, {'web': {'expose': {'default': True}}}, {'web': {'expose': False}},
                      {'web': {'exposed': {'default': False}}}, {'web': {'expose': {}}},
                      {'web': {'expose': {'default': False}}, 'websecure': {'expose': {'default': False}}}):
            with self.subTest(ports=ports):
                self.assertRejected(with_ports(ports), 'ports')
        self.assertRejected(manifests.helm_problems([]), 'HelmChartConfig')

    def test_routes_use_websecure_with_tls_and_name_no_certificate(self):
        for doc in manifests.load('ingress.yaml'):
            annotations = doc['metadata']['annotations']
            self.assertEqual(annotations['traefik.ingress.kubernetes.io/router.tls'], 'true')
            self.assertNotIn('tls', doc['spec'])  # no secretName: the default store's certificate
        for doc in manifests.load('ingressroutes.yaml'):
            self.assertEqual(doc['spec']['entryPoints'], ['websecure'])
            self.assertEqual(doc['spec']['tls'], {})


# --- the probe cases, against local TLS servers on 127.0.0.1 ---------------------------------

class Quiet:
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass


class HealthyTLS(Quiet, socketserver.ThreadingTCPServer):
    """A TLS server that answers every request with 200, as the route to the backend does."""

    def __init__(self, certfile, keyfile):
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.rfile.readline()
                self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok')
        super().__init__(('127.0.0.1', 0), Handler)
        context = tls_probe.server_context(certfile, keyfile)
        self.socket = context.wrap_socket(self.socket, server_side=True)


class PlainAnswer(Quiet, socketserver.ThreadingTCPServer):
    def __init__(self, answer):
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.rfile.readline()
                self.wfile.write(answer)
        super().__init__(('127.0.0.1', 0), Handler)


REAL_CONNECT = socket.create_connection


def loopback(address, timeout=None, *args, **kwargs):
    """Every name and address resolves to 127.0.0.1, like the aliases on the check network."""
    return REAL_CONNECT(('127.0.0.1', address[1]), timeout, *args, **kwargs)


def serve(server, stack):
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    return server.server_address[1]


@needs_openssl
class ProbeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dirs = Dirs()
        ca, ip, forged, fake = (cls.dirs.new() for _ in range(4))
        for args in (('ca', ca, f'IP:{IP}'), ('issue', ca, ip, f'IP:{IP}')):
            result = run_script(*args)
            if result.returncode:
                raise RuntimeError(result.stderr)
        hand_sign(ca, f'IP:{IP},DNS:{NAME}', forged)  # as the live check's forged certificate
        # Stands in for Traefik's built-in default: self-signed, with its subject.
        subprocess.run(['openssl', 'req', '-x509', '-new', '-noenc', '-newkey', 'ec', '-pkeyopt',
                        'ec_paramgen_curve:P-256', '-days', '1', '-subj', '/CN=TRAEFIK DEFAULT CERT',
                        '-addext', f'subjectAltName=IP:{IP},DNS:{NAME}',
                        '-keyout', str(fake / 'tls.key'), '-out', str(fake / 'tls.crt')], capture_output=True, check=True)
        cls.ca, cls.certs = ca / 'ca.pem', {'ip': ip, 'forged': forged, 'default': fake}
        cls.stack = contextlib.ExitStack()
        cls.ports = {name: serve(HealthyTLS(d / 'tls.crt', d / 'tls.key'), cls.stack) for name, d in cls.certs.items()}

    @classmethod
    def tearDownClass(cls):
        cls.stack.close()
        cls.dirs.close()

    def spec(self, variant, served=None, mutant=None):
        return {'variant': variant, 'cafile': str(self.ca), 'ip': IP, 'name': NAME,
                'port': self.ports[served or variant], 'closed_ports': [],
                'certfile': str(self.certs['ip' if variant == 'default' else variant] / 'tls.crt'), 'mutant': mutant}

    def tls_results(self, spec):
        """Every case but plain HTTP on the TLS port (a Python TLS server is not Traefik)."""
        cases_module.apply_mutant(spec.get('mutant'))
        return {case: (expected, probe()[0]) for case, expected, probe in cases_module.cases(spec)
                if not case.startswith('plaintext-')}

    def setUp(self):
        for patcher in (mock.patch.object(tls_probe, 'client_context', tls_probe.client_context),
                        mock.patch.object(tls_probe.socket, 'create_connection', loopback)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_every_variant_passes(self):
        for variant in ('default', 'ip', 'forged'):
            with self.subTest(variant=variant):
                results = self.tls_results(self.spec(variant))
                self.assertEqual({c: got for c, (want, got) in results.items()},
                                 {c: want for c, (want, got) in results.items()})

    def test_case_tables(self):
        names = {v: [c for c, _, _ in cases_module.cases({**self.spec(v), 'closed_ports': [80]})] for v in
                 ('default', 'ip', 'forged')}
        self.assertEqual(names['ip'][:2], ['trusted-ip', 'by-name'])
        self.assertEqual(names['forged'][:2], ['forged-ip', 'forged-by-name'])
        self.assertIn('control-no-verify', names['default'])
        for v in names:
            self.assertIn('plaintext-80', names[v])
            self.assertIn('served-sni-unknown', names[v])
        self.assertEqual(orchestrator.CLOSED_PORTS[0], 80)

    def failing(self, spec):
        return sorted(c for c, (want, got) in self.tls_results(spec).items() if want != got)

    def test_mutant_wrong_certificate_served(self):
        self.assertEqual(self.failing(self.spec('ip', served='forged')),
                         ['by-name', 'served-no-sni', 'served-sni-name', 'served-sni-unknown', 'trusted-ip'])

    def test_mutant_store_missing_serves_the_default(self):
        self.assertEqual(self.failing(self.spec('ip', served='default')),
                         ['by-name', 'served-no-sni', 'served-sni-name', 'served-sni-unknown', 'trusted-ip'])

    def test_mutant_client_without_hostname_check(self):
        self.assertEqual(self.failing(self.spec('ip', mutant='no-hostname')), ['by-name'])
        self.assertEqual(self.failing(self.spec('forged', mutant='no-hostname')), [])  # the chain still fails

    def test_mutant_client_without_verification(self):
        self.assertEqual(self.failing(self.spec('default', mutant='no-verify')), ['by-name', 'trusted-ip'])
        self.assertEqual(self.failing(self.spec('forged', mutant='no-verify')), ['forged-by-name', 'forged-ip'])

    def test_unknown_variant_or_mutant(self):
        with self.assertRaises(ValueError):
            cases_module.cases(self.spec('ip') | {'variant': 'none'})
        with self.assertRaises(ValueError):
            cases_module.apply_mutant('nothing')

    def test_plain_http_on_the_tls_port(self):
        with contextlib.ExitStack() as stack:
            traefik = serve(PlainAnswer(b'HTTP/1.1 404 Not Found\r\nContent-Length: 19\r\n\r\n404 page not found\n'),
                            stack)
            backend = serve(PlainAnswer(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok'), stack)
            other404 = serve(PlainAnswer(b'HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nno route\n'), stack)
            silent = serve(PlainAnswer(b''), stack)
            self.assertEqual(cases_module.plain_on_tls_port(IP, traefik)[0], 'gateway-404')
            self.assertEqual(cases_module.plain_on_tls_port(IP, backend)[0], 'served')
            self.assertEqual(cases_module.plain_on_tls_port(IP, other404)[0], 'served')
            self.assertEqual(cases_module.plain_on_tls_port(IP, silent)[0], 'refused')
        self.assertEqual(cases_module.plain_on_tls_port(IP, self.ports['ip'])[0], 'refused')  # TLS-only server

    def test_run_reports_each_case_and_returns_failures(self):
        out = io.StringIO()
        spec = self.spec('ip', mutant='no-hostname') | {'closed_ports': []}
        with mock.patch.object(cases_module, 'plain_on_tls_port', return_value=('gateway-404', 'stub')):
            failures = cases_module.run(spec, out=out)
        self.assertEqual(len(failures), 1)
        self.assertIn('variant=ip case=trusted-ip expected=ok got=ok', out.getvalue())


# --- the live check's orchestration, without Docker ----------------------------------------

CERTS = {name: name.encode() for name in orchestrator.WANTED}


class Orchestration(unittest.TestCase):
    def test_certificate_script_never_exports_the_ca_key(self):
        script = orchestrator.certificate_script('10.231.5.10')
        self.assertNotIn('ca.key', script.split('tar -cf -', 1)[1])
        self.assertIn('IP:10.231.5.10', script)
        self.assertNotIn('DNS:', script.split('openssl req', 1)[0], 'the script itself gets IP: only')
        self.assertIn(f'subjectAltName=IP:10.231.5.10,DNS:{orchestrator.NAME}', script)  # the forged one
        self.assertEqual(orchestrator.WANTED,
                         ('ca/ca.pem', 'ip/tls.crt', 'ip/tls.key', 'forged/tls.crt', 'forged/tls.key'))

    def test_gateway_files_per_variant_and_mutant(self):
        default = orchestrator.gateway_files('default', CERTS, None)
        self.assertEqual(sorted(default), ['config/dynamic/routes.toml', 'config/traefik.toml'])
        ip = orchestrator.gateway_files('ip', CERTS, None)
        self.assertEqual(ip['config/certs/tls.crt'], (b'ip/tls.crt', 0o644))
        self.assertEqual(ip['config/certs/tls.key'], (b'ip/tls.key', 0o600))
        self.assertIn('config/dynamic/store.toml', ip)
        self.assertEqual(orchestrator.gateway_files('forged', CERTS, None)['config/certs/tls.crt'][0], b'forged/tls.crt')
        self.assertNotIn('config/dynamic/store.toml', orchestrator.gateway_files('ip', CERTS, 'no-store'))
        self.assertIn('config/dynamic/store.toml', orchestrator.gateway_files('forged', CERTS, 'no-store'))
        self.assertEqual(orchestrator.gateway_files('ip', CERTS, 'wrong-cert')['config/certs/tls.crt'][0],
                         b'forged/tls.crt')
        self.assertIn(b':80', orchestrator.gateway_files('ip', CERTS, 'listen-80')['config/traefik.toml'][0])
        self.assertEqual(list(tomllib.loads(ip['config/traefik.toml'][0].decode())['entryPoints']), ['websecure'])

    def test_probe_spec(self):
        spec = orchestrator.probe_spec('forged', '10.231.5.10', 'no-hostname')
        self.assertEqual((spec['certfile'], spec['port'], spec['mutant'], spec['name']),
                         ('/tls/forged.crt', 443, 'no-hostname', orchestrator.NAME))
        self.assertIsNone(orchestrator.probe_spec('ip', '10.231.5.10', 'no-store')['mutant'])  # a gateway mutant
        self.assertEqual(orchestrator.probe_spec('default', '10.231.5.10', None)['certfile'], '/tls/ip.crt')

    def test_tar_owner_modes_and_round_trip(self):
        data = orchestrator.tar_of({'config/certs/tls.key': (b'k', 0o600), 'config/traefik.toml': (b't', 0o644)}, 65534)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            members = {m.name: m for m in tar.getmembers()}
        self.assertEqual(sorted(members), ['config', 'config/certs', 'config/certs/tls.key', 'config/traefik.toml'])
        self.assertEqual(members['config/certs/tls.key'].mode, 0o600)
        self.assertTrue(all(m.uid == 65534 for m in members.values()))
        self.assertEqual(orchestrator.untar(data), {'config/certs/tls.key': b'k', 'config/traefik.toml': b't'})

    def fake_docker(self, calls, fail_on=None, cert_tar=None):
        def docker(*args, data=None, check=True, timeout=None):
            calls.append(args)
            if fail_on and fail_on(args):
                raise RuntimeError(f'docker {args[0]} failed: boom')
            stdout = cert_tar if args[:2] == ('run', '--rm') else b'29.0\n'
            return mock.Mock(returncode=0, stdout=stdout, stderr=b'')
        return docker

    def test_cleanup_after_a_failed_start_removes_only_its_own(self):
        calls = []
        cert_tar = orchestrator.tar_of({name: (b'x', 0o644) for name in orchestrator.WANTED}, 65534)
        fail = self.fake_docker(calls, fail_on=lambda a: a[0] == 'start' and a[1].endswith('-probe'), cert_tar=cert_tar)
        with mock.patch.object(orchestrator, 'docker', side_effect=fail), mock.patch('builtins.print'):
            self.assertEqual(orchestrator.main([]), 1)
        removed = [a[2] for a in calls if a[:2] == ('rm', '-f')]
        prefix = removed[0].rsplit('-', 1)[0]
        self.assertRegex(prefix, r'^cirrus-gwtls-[0-9a-f]{10}$')
        self.assertEqual(sorted(removed), [f'{prefix}-backend', f'{prefix}-probe'])
        self.assertIn(('network', 'rm', f'{prefix}-net'), calls)
        create = next(a for a in calls if a[:2] == ('network', 'create'))
        self.assertIn('--internal', create)

    def test_generator_that_leaks_the_ca_key_fails(self):
        calls = []
        leaky = orchestrator.tar_of({**{n: (b'x', 0o644) for n in orchestrator.WANTED}, 'ca/ca.key': (b'k', 0o600)}, 1)
        with mock.patch.object(orchestrator, 'docker', side_effect=self.fake_docker(calls, cert_tar=leaky)):
            with self.assertRaisesRegex(RuntimeError, 'expected'):
                orchestrator.generate_certificates('cirrus-gwtls-x', '10.231.5.10')

    def test_containers_are_hardened_and_the_gateway_binds_443_without_capabilities(self):
        for flag in ('ALL', 'no-new-privileges:true'):
            self.assertIn(flag, orchestrator.HARDENING)
        calls = []
        check = orchestrator.Check()
        check.ip = '10.231.5.10'
        with mock.patch.object(orchestrator, 'docker', side_effect=self.fake_docker(calls)):
            check.gateway('ip', CERTS)
        create = next(a for a in calls if a[0] == 'create')
        self.assertIn('net.ipv4.ip_unprivileged_port_start=0', create)
        self.assertIn(f'{orchestrator.NOBODY}:{orchestrator.NOBODY}', create)
        self.assertIn(check.traefik, create)

    def test_no_docker_is_a_failure_not_a_skip(self):
        with mock.patch.object(orchestrator, 'docker', side_effect=OSError('no docker')), \
                mock.patch('builtins.print'):
            self.assertEqual(orchestrator.main([]), 2)


if __name__ == '__main__':
    unittest.main()
