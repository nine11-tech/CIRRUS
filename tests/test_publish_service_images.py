"""Offline tests for scripts/build/publish_service_images.py (S03, #61).

A small in-process registry (OCI distribution API subset) on 127.0.0.1 stands in for GHCR, and
each test builds five synthetic OCI archives in a throwaway git checkout. Nothing leaves the host.
"""
import base64
import contextlib
import email.message
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import tomllib
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('publish_service_images', ROOT / 'scripts/build/publish_service_images.py')
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import pins  # noqa: E402

INDEX = 'application/vnd.oci.image.index.v1+json'
MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
LABEL = 'org.opencontainers.image.revision'
USER, KEY = 'synthetic-user', 'synthetic-registry-key-0123456789'


def placeholder(service):
    return f'ghcr.io/nine11-tech/cirrus-{service}:0.0.0-placeholder@sha256:' + '0' * 64


def unpublished_manifest(text):
    """versions.toml text with the five service images (and the two opt-in images) back at "tbd"
    with their placeholders, so these tests do not change when the images are published and pinned."""
    for service in (*publish.SERVICES, *publish.ALSO):
        start, end = publish.table_span(text, f'cirrus-{service}')
        body = text[start:end]
        body = re.sub(r'^placeholder = .*\n', '', body, flags=re.M)
        body = re.sub(r'^current = .*$', f'current = "built locally from infrastructure/docker/{service}, not published"',
                      body, count=1, flags=re.M)
        body = re.sub(r'^target = .*$', f'target = "TBD"\nplaceholder = "{placeholder(service)}"', body, count=1, flags=re.M)
        body = re.sub(r'^status = .*$', 'status = "tbd"', body, count=1, flags=re.M)
        text = text[:start] + body + text[end:]
    return text


def unpublished_fixture(text):
    for service in (*publish.SERVICES, *publish.ALSO):
        text = re.sub(rf'image: \S*/cirrus-{service}:\S+@sha256:[0-9a-f]{{64}}', f'image: {placeholder(service)}', text)
    return text


def sha(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def oci_archive(path, service, revision):
    """An OCI layout tar with an index of linux/amd64 and linux/arm64 manifests, labelled `revision`."""
    blobs, entries = {}, []
    for arch in ('amd64', 'arm64'):
        layer = f'synthetic layer {service} {arch}'.encode()
        config = json.dumps({'architecture': arch, 'os': 'linux', 'rootfs': {'type': 'layers'},
                             'config': {'Labels': {LABEL: revision} if revision else {}}}).encode()
        manifest = json.dumps({'schemaVersion': 2, 'mediaType': MANIFEST,
                               'config': {'mediaType': 'application/vnd.oci.image.config.v1+json',
                                          'digest': sha(config), 'size': len(config)},
                               'layers': [{'mediaType': 'application/vnd.oci.image.layer.v1.tar+gzip',
                                           'digest': sha(layer), 'size': len(layer)}]}).encode()
        for blob in (layer, config, manifest):
            blobs[sha(blob)] = blob
        entries.append({'mediaType': MANIFEST, 'digest': sha(manifest), 'size': len(manifest),
                        'platform': {'os': 'linux', 'architecture': arch}})
    index = json.dumps({'schemaVersion': 2, 'mediaType': INDEX, 'manifests': entries}).encode()
    blobs[sha(index)] = index
    layout = json.dumps({'schemaVersion': 2, 'manifests': [{'mediaType': INDEX, 'digest': sha(index),
                                                            'size': len(index)}]}).encode()
    with tarfile.open(path, 'w') as tar:
        for name, data in [('index.json', layout), ('oci-layout', b'{"imageLayoutVersion":"1.0.0"}')] + \
                [(f'blobs/sha256/{d.removeprefix("sha256:")}', b) for d, b in blobs.items()]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return sha(index), {f'linux/{e["platform"]["architecture"]}': e['digest'] for e in entries}


class FakeRegistry:
    """Blobs and manifests in memory. auth=True demands a bearer from /token for USER:KEY."""

    def __init__(self, auth=False, serve_other_bytes=False, realm=None, anonymous_pull=False, manifest_status=None):
        self.blobs, self.manifests, self.uploads = {}, {}, {}
        self.auth, self.serve_other_bytes, self.requests = auth, serve_other_bytes, []
        self.realm = realm
        # Like GHCR for a public package: anonymous_pull issues a token without credentials for a
        # pull-only scope and answers 403 to an anonymous scope that asks for push.
        self.anonymous_pull, self.manifest_status, self.token_scopes = anonymous_pull, manifest_status, []
        self.token_status = None
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body=b'', headers=None):
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(body)

            def handle_any(self):
                url = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get('Content-Length') or 0)
                data = self.rfile.read(length) if length else b''
                fake.requests.append((self.command, url.path, self.headers.get('Authorization')))
                if url.path == '/token':
                    scope = urllib.parse.parse_qs(url.query).get('scope', [''])[0]
                    fake.token_scopes.append((scope, bool(self.headers.get('Authorization'))))
                    if fake.token_status:
                        return self.reply(fake.token_status, b'{"errors":[{"code":"DENIED"}]}')
                    if fake.anonymous_pull and not self.headers.get('Authorization'):
                        if scope.split(':')[-1] != 'pull':
                            return self.reply(403, b'{"errors":[{"code":"DENIED"}]}')
                        return self.reply(200, json.dumps({'token': 'issued-bearer-value'}).encode())
                    expected = 'Basic ' + base64.b64encode(f'{USER}:{KEY}'.encode()).decode()
                    if self.headers.get('Authorization') != expected:
                        return self.reply(401, b'{"errors":[{"code":"DENIED"}]}')
                    return self.reply(200, json.dumps({'token': 'issued-bearer-value'}).encode())
                if fake.auth and self.headers.get('Authorization') != 'Bearer issued-bearer-value':
                    realm = fake.realm or f'http://{self.headers["Host"]}/token'
                    return self.reply(401, b'{}', {'WWW-Authenticate': f'Bearer realm="{realm}",service="fake"'})
                parts = url.path.split('/')
                if parts[:2] != ['', 'v2']:
                    return self.reply(404)
                if '/blobs/uploads/' in url.path:
                    repository = url.path[len('/v2/'):url.path.index('/blobs/uploads/')]
                    if self.command == 'POST':
                        upload = uuid.uuid4().hex
                        fake.uploads[upload] = repository
                        return self.reply(202, headers={'Location': f'/v2/{repository}/blobs/uploads/{upload}'})
                    digest = urllib.parse.parse_qs(url.query)['digest'][0]
                    if sha(data) != digest:
                        return self.reply(400, b'{"errors":[{"code":"DIGEST_INVALID"}]}')
                    fake.blobs[(repository, digest)] = data
                    return self.reply(201)
                if '/blobs/' in url.path:
                    repository, _, digest = url.path[len('/v2/'):].partition('/blobs/')
                    return self.reply(200 if (repository, digest) in fake.blobs else 404)
                if '/manifests/' in url.path:
                    repository, _, reference = url.path[len('/v2/'):].partition('/manifests/')
                    if fake.manifest_status and self.command == 'GET':
                        return self.reply(fake.manifest_status, b'{"errors":[{"code":"DENIED"}]}')
                    if self.command == 'PUT':
                        document = json.loads(data)
                        children = [d['digest'] for d in document.get('manifests', [])]
                        children += [d['digest'] for d in [document.get('config', {})] + document.get('layers', []) if d]
                        if any((repository, c) not in fake.blobs and (repository, c) not in fake.manifests
                               for c in children):
                            return self.reply(400, b'{"errors":[{"code":"MANIFEST_BLOB_UNKNOWN"}]}')
                        record = (self.headers['Content-Type'], data)
                        fake.manifests[(repository, reference)] = record
                        fake.manifests[(repository, sha(data))] = record
                        return self.reply(201, headers={'Docker-Content-Digest': sha(data)})
                    if (repository, reference) not in fake.manifests:
                        return self.reply(404)
                    media_type, body = fake.manifests[(repository, reference)]
                    if fake.serve_other_bytes:
                        body = body + b' '
                    return self.reply(200, body, {'Content-Type': media_type, 'Docker-Content-Digest': sha(body)})
                return self.reply(404)

            do_GET = do_HEAD = do_POST = do_PUT = handle_any

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.registry = f'127.0.0.1:{self.server.server_address[1]}/nine11-tech'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                           *args], capture_output=True, text=True, check=True).stdout.strip()


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for rel, unpublished in ((publish.MANIFEST, unpublished_manifest), (publish.FIXTURE, unpublished_fixture)):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(unpublished((ROOT / rel).read_text(encoding='utf-8')), encoding='utf-8')
        (self.root / '.gitignore').write_text('.local/\n')
        git(self.root, 'init', '-q')
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '-m', 'synthetic')
        self.head = git(self.root, 'rev-parse', 'HEAD')
        out = self.root / publish.OUT
        out.mkdir(parents=True)
        services = {}
        for service in publish.SERVICES:
            index, manifests = oci_archive(out / f'{service}.tar', service, self.head)
            services[service] = {'archive': f'{service}.tar', 'sha256': publish.service_images.file_sha256(out / f'{service}.tar'),
                                 'index': index, 'manifests': manifests}
        self.record = {'commit': self.head, 'clean': True, 'platforms': list(publish.PLATFORMS), 'rebuild': True,
                       'buildkit': 'synthetic', 'source_date_epoch': 0, 'services': services}
        self.write_record()
        environment = {k: v for k, v in os.environ.items() if k not in (publish.ENV_USER, publish.ENV_KEY)}
        environment['DOCKER_CONFIG'] = str(self.root / 'no-docker-config')
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_record(self):
        (self.root / publish.OUT / publish.RECORD).write_text(json.dumps(self.record))

    def run_main(self, *args, registry=None, commit=None):
        out = io.StringIO()
        argv = ['--root', str(self.root), '--commit', commit or self.head, '--local-registry']
        if registry:
            argv += ['--registry', registry]
        with contextlib.redirect_stdout(out), mock.patch.object(publish, 'run_pins', return_value=0):
            code = publish.main(argv + list(args))
        return code, out.getvalue()

    def manifest(self):
        return tomllib.loads((self.root / publish.MANIFEST).read_text())

    def assertUnpinned(self):
        self.assertEqual(self.manifest()['images']['cirrus-auth']['status'], 'tbd')
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')

    # publishing
    def test_publish_pushes_reads_back_and_pins(self):
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(code, 0, output)
            tag = f'git-{self.head[:12]}'
            for service in publish.SERVICES:
                index = self.record['services'][service]['index']
                repository = f'nine11-tech/cirrus-{service}'
                self.assertEqual(sha(registry.manifests[(repository, tag)][1]), index)
                reference = f'{registry.registry}/cirrus-{service}:{tag}@{index}'
                entry = self.manifest()['images'][f'cirrus-{service}']
                self.assertEqual((entry['target'], entry['current'], entry['status']), (reference, reference, 'candidate'))
                self.assertNotIn('placeholder', entry)
                self.assertIn(f'image: {reference}', (self.root / publish.FIXTURE).read_text())
            fixture = (self.root / publish.FIXTURE).read_text()
            for service in publish.SERVICES:
                self.assertNotIn(f'cirrus-{service}:0.0.0-placeholder', fixture)
            # pins.py itself is run on ghcr.io references in PinTests: its image rule has no registry port.
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(publish.main(['--root', str(self.root), '--verify', '--local-registry']), 0, out.getvalue())

    def commit_tree(self, message='edit'):
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '-m', message)
        self.head = git(self.root, 'rev-parse', 'HEAD')
        self.record['commit'] = self.head
        for service in publish.SERVICES:
            path = self.root / publish.OUT / f'{service}.tar'
            index, manifests = oci_archive(path, service, self.head)
            self.record['services'][service].update(sha256=publish.service_images.file_sha256(path), index=index,
                                                   manifests=manifests)
        self.write_record()

    def assertNothingPushed(self, registry):
        self.assertEqual([r for r in registry.requests if r[0] in ('POST', 'PUT')], [])

    # pins: decided before the push, written together after it
    def test_an_entry_pinned_to_another_digest_is_refused_before_any_push(self):
        manifest = self.root / publish.MANIFEST
        other = 'ghcr.io/nine11-tech/cirrus-auth:git-000000000000@sha256:' + 'e' * 64
        text, _ = publish.pin_manifest(manifest.read_text(), {'auth': other})
        manifest.write_text(text)
        self.commit_tree('auth pinned earlier')
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(code, 2, output)
            self.assertIn('cirrus-auth is already pinned to', output)
            self.assertNothingPushed(registry)
        self.assertEqual(git(self.root, 'status', '--porcelain'), '')

    def test_a_placeholder_missing_from_the_fixture_is_refused_before_any_push(self):
        fixture = self.root / publish.FIXTURE
        fixture.write_text(fixture.read_text().replace(placeholder('students'), placeholder('students-renamed')))
        self.commit_tree('fixture without the students placeholder')
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(code, 2, output)
            self.assertIn(f'does not name {placeholder("students")}', output)
            self.assertNothingPushed(registry)

    def test_a_failed_second_write_restores_the_first_file(self):
        real, calls = os.replace, []

        def second_fails(source, target):
            calls.append(Path(target).name)
            if len(calls) == 2:
                raise OSError(28, 'No space left on device (synthetic)')
            return real(source, target)

        before = {rel: (self.root / rel).read_bytes() for rel in (publish.MANIFEST, publish.FIXTURE)}
        with FakeRegistry() as registry, mock.patch.object(publish.os, 'replace', side_effect=second_fails):
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 1, output)
        self.assertIn('No space left on device', output)
        self.assertEqual(calls, ['versions.toml', 'values-fixture.yaml'])
        for rel, data in before.items():
            self.assertEqual((self.root / rel).read_bytes(), data, rel)
        self.assertUnpinned()   # also: no temporary file is left behind

    def test_a_failed_temporary_write_changes_nothing(self):
        real, calls = Path.write_text, []

        def second_fails(self_path, *args, **kwargs):
            calls.append(self_path.name)
            if '.pin-' in self_path.name and len([c for c in calls if '.pin-' in c]) == 2:
                raise OSError(28, 'No space left on device (synthetic)')
            return real(self_path, *args, **kwargs)

        with FakeRegistry() as registry, mock.patch.object(Path, 'write_text', second_fails):
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 1, output)
        self.assertUnpinned()

    # the release values template (#209)
    def fake_release_values(self, body):
        script = self.root / publish.RELEASE_VALUES
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text('import sys\n' + body)
        self.commit_tree('synthetic release_values.py')

    def test_without_release_values_the_next_step_is_printed(self):
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 0, output)
        self.assertIn(f'{publish.RELEASE_VALUES} is not in this tree', output)
        self.assertIn('NEXT: ', output)
        self.assertIn('make release-values-pin', output)

    def test_release_values_without_pin_images_prints_the_next_step(self):
        self.fake_release_values('print("usage: release_values.py [--values FILE] [--self-test]")\n')
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 0, output)
        self.assertIn('has no --pin-images here', output)
        self.assertIn('make release-values-pin', output)

    def test_release_values_pin_images_runs_after_the_pins(self):
        self.fake_release_values(
            'if sys.argv[1:] == ["--help"]:\n    print("usage: release_values.py [--pin-images]")\n'
            'elif sys.argv[1:] == ["--pin-images"]:\n'
            '    text = open("infrastructure/versions.toml").read()\n'
            '    print("synthetic pin-images saw", text.count("127.0.0.1:") // 2, "new pins")\n'
            'else:\n    sys.exit(3)\n')
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 0, output)
        self.assertIn(f'synthetic pin-images saw {len(publish.SERVICES)} new pins', output)
        self.assertNotIn('NEXT: ', output)
        self.assertLess(output.index('pinned 5 images'), output.index('synthetic pin-images saw'))

    def test_a_failing_release_values_pin_fails_the_publish(self):
        self.fake_release_values(
            'if sys.argv[1:] == ["--help"]:\n    print("usage: release_values.py [--pin-images]")\n'
            'else:\n    print("FAIL: synthetic template problem", file=sys.stderr)\n    sys.exit(1)\n')
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 1, output)
        self.assertIn('FAIL: synthetic template problem', output)
        self.assertIn('--pin-images failed', output)

    def test_existing_blobs_are_not_uploaded_again(self):
        with FakeRegistry() as registry:
            self.assertEqual(self.run_main(registry=registry.registry)[0], 0)
            git(self.root, 'checkout', '-q', '--', '.')
            uploads = sum(1 for method, *_ in registry.requests if method == 'POST')
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(code, 0, output)
            self.assertEqual(sum(1 for method, *_ in registry.requests if method == 'POST'), uploads)
            self.assertIn('(0 new)', output)

    def test_readback_with_other_bytes_fails_and_pins_nothing(self):
        with FakeRegistry(serve_other_bytes=True) as registry:
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 1, output)
        self.assertIn('reads back as', output)
        self.assertUnpinned()

    def test_bearer_login_from_the_environment_is_never_printed(self):
        with FakeRegistry(auth=True) as registry, \
                mock.patch.dict(os.environ, {publish.ENV_USER: USER, publish.ENV_KEY: KEY}):
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(code, 0, output)
            self.assertTrue(any(auth == 'Bearer issued-bearer-value' for *_, auth in registry.requests))
        self.assertNotIn(KEY, output)
        self.assertNotIn('issued-bearer-value', output)

    def test_bearer_login_from_docker_config(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        with FakeRegistry(auth=True) as registry:
            host = registry.registry.split('/')[0]
            (folder / 'config.json').write_text(json.dumps(
                {'auths': {host: {'auth': base64.b64encode(f'{USER}:{KEY}'.encode()).decode()}}}))
            with mock.patch.dict(os.environ, {'DOCKER_CONFIG': str(folder)}):
                code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 0, output)
        self.assertNotIn(KEY, output)

    def test_wrong_login_fails_without_printing_it(self):
        with FakeRegistry(auth=True) as registry, \
                mock.patch.dict(os.environ, {publish.ENV_USER: USER, publish.ENV_KEY: 'wrong-' + KEY}):
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 1, output)
        self.assertIn('token service refused', output)
        self.assertNotIn(KEY, output)
        self.assertUnpinned()

    def test_no_login_for_a_registry_that_needs_one_fails(self):
        with FakeRegistry(auth=True) as registry:
            code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 1, output)
        self.assertUnpinned()

    def test_half_a_login_is_refused(self):
        with FakeRegistry() as registry, mock.patch.dict(os.environ, {publish.ENV_USER: USER}):
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(registry.requests, [])
        self.assertEqual(code, 2, output)

    # token scopes (#61): --verify asks only for pull; publishing asks for pull,push
    def published_then_public(self, registry):
        """Publish to `registry` without auth, then make it act like GHCR for a public package."""
        git(self.root, 'checkout', '-q', '--', '.')   # a subtest publishes again from the unpinned tree
        code, output = self.run_main(registry=registry.registry)
        self.assertEqual(code, 0, output)
        registry.auth, registry.anonymous_pull = True, True
        registry.token_scopes.clear()

    def run_verify(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = publish.main(['--root', str(self.root), '--verify', '--local-registry'])
        return code, out.getvalue()

    def test_verify_asks_for_a_pull_only_scope_and_passes_anonymously(self):
        with FakeRegistry() as registry:
            self.published_then_public(registry)
            code, output = self.run_verify()
            self.assertEqual(code, 0, output)
            self.assertIn('PASS: the 5 pinned images read back', output)
            self.assertEqual(sorted(registry.token_scopes),
                             sorted((f'repository:nine11-tech/cirrus-{s}:pull', False) for s in publish.SERVICES))
            self.assertTrue(all(auth in (None, 'Bearer issued-bearer-value') for *_, auth in registry.requests))

    def test_verify_with_credentials_still_asks_only_for_pull(self):
        with FakeRegistry() as registry:
            self.published_then_public(registry)
            registry.anonymous_pull = False
            out = io.StringIO()
            with mock.patch.dict(os.environ, {publish.ENV_USER: USER, publish.ENV_KEY: KEY}), \
                    contextlib.redirect_stdout(out):
                problems = publish.verify(self.root, True, anonymous=False)
            self.assertEqual(problems, [], out.getvalue())
            self.assertEqual(sorted(registry.token_scopes),
                             sorted((f'repository:nine11-tech/cirrus-{s}:pull', True) for s in publish.SERVICES))

    def test_publish_still_asks_for_pull_and_push(self):
        with FakeRegistry(auth=True) as registry, \
                mock.patch.dict(os.environ, {publish.ENV_USER: USER, publish.ENV_KEY: KEY}):
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(code, 0, output)
            scopes = {scope for scope, _ in registry.token_scopes}
            self.assertEqual(scopes, {f'repository:nine11-tech/cirrus-{s}:pull,push' for s in publish.SERVICES})
            self.assertTrue(all(sent for _, sent in registry.token_scopes))

    def test_a_push_scope_without_credentials_is_refused_like_ghcr(self):
        """The fake is a real check: an anonymous pull,push token request gets 403, as on GHCR."""
        with FakeRegistry() as registry:
            self.published_then_public(registry)
            client = publish.Registry(registry.registry.split('/')[0], plain_http=True, push=True)
            with self.assertRaises(publish.RegistryError) as raised:
                client.manifest_digest('nine11-tech/cirrus-auth', 'sha256:' + '0' * 64)
            self.assertIn('refused (403) an anonymous pull,push token', str(raised.exception))

    def test_verify_fails_closed_when_the_token_is_refused(self):
        # 401: no anonymous tokens at all; 403: a private package refuses even a pull-only scope
        for status in (401, 403):
            with self.subTest(status=status), FakeRegistry() as registry:
                self.published_then_public(registry)
                registry.anonymous_pull = False
                registry.token_status = None if status == 401 else 403
                code, output = self.run_verify()
                self.assertEqual(code, 1, output)
                self.assertNotIn('PASS', output)
                for service in publish.SERVICES:
                    self.assertIn(f'FAIL: cirrus-{service}: 127.0.0.1:', output)
                self.assertIn(f'the token service refused ({status}) an anonymous pull token '
                              f'for nine11-tech/cirrus-auth; is the package public?', output)

    def test_verify_fails_closed_when_the_manifest_read_is_refused(self):
        for status in (401, 403):
            with self.subTest(status=status), FakeRegistry() as registry:
                self.published_then_public(registry)
                registry.manifest_status = status
                code, output = self.run_verify()
                self.assertEqual(code, 1, output)
                self.assertNotIn('PASS', output)
                for service in publish.SERVICES:
                    self.assertIn(f'FAIL: cirrus-{service}: nine11-tech/cirrus-{service}: read back sha256:', output)
                self.assertIn(f'HTTP {status}', output)

    # refusals before any network use
    def assertRefused(self, fragment, *args, commit=None):
        with FakeRegistry() as registry:
            code, output = self.run_main(*args, registry=registry.registry, commit=commit)
            self.assertEqual(registry.requests, [], output)
        self.assertEqual(code, 2, output)
        self.assertIn(fragment, output)
        self.assertUnpinned()

    def test_commit_must_be_head(self):
        self.assertRefused('not the intended commit', commit='0' * 40)

    def test_commit_must_be_full(self):
        self.assertRefused('full 40-hex commit', commit=self.head[:12])

    def test_tree_must_be_clean(self):
        (self.root / 'stray.txt').write_text('x')
        with FakeRegistry() as registry:
            code, output = self.run_main(registry=registry.registry)
            self.assertEqual(registry.requests, [])
        self.assertEqual(code, 2, output)
        self.assertIn('not clean', output)

    def test_record_must_name_the_commit(self):
        self.record['commit'] = '1' * 40
        self.write_record()
        self.assertRefused('was built from')

    def test_record_must_cover_the_rebuild_both_platforms_and_all_services(self):
        for change, fragment in ((('rebuild', False), 'no-cache rebuild'), (('clean', False), 'not clean during'),
                                 (('platforms', ['linux/amd64']), 'platforms')):
            with self.subTest(change=change):
                saved = self.record[change[0]]
                self.record[change[0]] = change[1]
                self.write_record()
                self.assertRefused(fragment)
                self.record[change[0]] = saved
        del self.record['services']['auth']
        self.write_record()
        self.assertRefused('services')

    def test_missing_record_is_refused(self):
        (self.root / publish.OUT / publish.RECORD).unlink()
        self.assertRefused('build.json is missing')

    def test_replaced_archive_is_refused(self):
        oci_archive(self.root / publish.OUT / 'students.tar', 'other', self.head)
        self.assertRefused('students: students.tar is not the archive the build recorded')

    def test_corrupted_blob_is_refused_even_with_a_matching_record(self):
        path = self.root / publish.OUT / 'notifications.tar'
        with tarfile.open(path) as tar:
            members = [(m, tar.extractfile(m).read()) for m in tar.getmembers()]
        with tarfile.open(path, 'w') as tar:
            for member, data in members:
                if member.name.startswith('blobs/') and data.startswith(b'synthetic layer'):
                    data = data.replace(b'synthetic', b'SYNTHETIC')
                tar.addfile(member, io.BytesIO(data))
        self.record['services']['notifications']['sha256'] = publish.service_images.file_sha256(path)
        self.write_record()
        self.assertRefused('does not hash to its name')

    def test_plain_http_only_to_loopback(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = publish.main(['--root', str(self.root), '--commit', self.head, '--local-registry',
                                 '--registry', 'ghcr.io/nine11-tech'])
        self.assertEqual(code, 2)
        self.assertIn('loopback host only', out.getvalue())

    def test_floating_tag_is_refused(self):
        self.assertRefused('non-floating', '--tag', 'latest')

    def test_check_source_only(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(publish.main(['--root', str(self.root), '--commit', self.head, '--check-source']), 0)
            self.assertEqual(publish.main(['--root', str(self.root), '--commit', '0' * 40, '--check-source']), 2)

    def test_credentials_are_never_an_argument(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            publish.main(['--help'])
        options = set(re.findall(r'--[a-z-]+', out.getvalue()))
        self.assertEqual(options, {'--help', '--commit', '--registry', '--tag', '--local-registry',
                                   '--check-source', '--verify', '--also', '--token-url', '--root'})


class AlsoTests(PublishTests):
    """--also migrations and --also teacher-web: the same run, refused as a whole when either fails.
    Inheriting PublishTests also runs every five-service case with the opt-in records present."""

    def setUp(self):
        super().setUp()
        self.project = uuid.uuid4().hex   # synthetic, generated per run
        index, manifests = oci_archive(self.root / publish.OUT / 'migrations.tar', 'migrations', self.head)
        self.record['also'] = {'migrations': {'archive': 'migrations.tar', 'index': index, 'manifests': manifests,
                                              'sha256': publish.service_images.file_sha256(self.root / publish.OUT / 'migrations.tar')}}
        self.write_record()
        web_out = self.root / publish.WEB_OUT
        web_out.mkdir(parents=True)
        index, manifests = oci_archive(web_out / 'image.tar', 'teacher-web', self.head)
        self.web = {'commit': self.head, 'clean': True, 'platforms': list(publish.PLATFORMS), 'rebuild': True,
                    'release': True, 'project_id': self.project, 'archive': 'image.tar', 'index': index,
                    'manifests': manifests, 'sha256': publish.service_images.file_sha256(web_out / 'image.tar')}
        self.write_web()
        os.environ[publish.PROJECT_SETTING] = self.project

    def write_web(self):
        (self.root / publish.WEB_OUT / publish.WEB_RECORD).write_text(json.dumps(self.web))

    BOTH = ('--also', 'migrations', '--also', 'teacher-web')

    def pinned_targets(self):
        return {k: v['target'] for k, v in self.manifest()['images'].items() if k.startswith('cirrus-')}

    def test_both_are_published_and_pinned_with_the_five(self):
        with FakeRegistry() as registry:
            code, output = self.run_main(*self.BOTH, registry=registry.registry)
            self.assertEqual(code, 0, output)
            tag = f'git-{self.head[:12]}'
            fixture = (self.root / publish.FIXTURE).read_text()
            for name, index in (('migrations', self.record['also']['migrations']['index']),
                                ('teacher-web', self.web['index'])):
                self.assertEqual(sha(registry.manifests[(f'nine11-tech/cirrus-{name}', tag)][1]), index)
                reference = f'{registry.registry}/cirrus-{name}:{tag}@{index}'
                entry = self.manifest()['images'][f'cirrus-{name}']
                self.assertEqual((entry['target'], entry['status']), (reference, 'candidate'))
                self.assertIn(f'image: {reference}', fixture)
                self.assertNotIn(f'cirrus-{name}:0.0.0-placeholder', fixture)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = publish.main(['--root', str(self.root), '--verify', '--local-registry', *self.BOTH])
            self.assertEqual(code, 0, out.getvalue())

    def test_the_five_references_do_not_depend_on_the_opt_in(self):
        with FakeRegistry() as registry:
            self.assertEqual(self.run_main(registry=registry.registry)[0], 0)
            alone = self.pinned_targets()
        self.assertEqual(alone['cirrus-migrations'], 'TBD')
        git(self.root, 'checkout', '-q', '--', '.')
        with FakeRegistry() as registry:
            self.assertEqual(self.run_main(*self.BOTH, registry=registry.registry)[0], 0)
            both = self.pinned_targets()
        port = re.compile(r'127\.0\.0\.1:\d+')
        for service in publish.SERVICES:
            self.assertEqual(port.sub('', alone[f'cirrus-{service}']), port.sub('', both[f'cirrus-{service}']))

    def refused(self, *args, needle):
        with FakeRegistry() as registry:
            code, output = self.run_main(*args, registry=registry.registry)
            self.assertEqual(code, 2, output)
            self.assertIn(needle, output)
            self.assertEqual(registry.manifests, {})
        self.assertUnpinned()

    def test_migrations_must_be_in_the_build_record(self):
        del self.record['also']
        self.write_record()
        self.refused('--also', 'migrations', needle='no migrations image')

    def test_a_changed_migrations_archive_is_refused(self):
        with open(self.root / publish.OUT / 'migrations.tar', 'ab') as handle:
            handle.write(b'\0' * 512)
        self.refused('--also', 'migrations', needle='migrations: migrations.tar is not the archive the build recorded')

    def test_teacher_web_needs_the_project_id(self):
        del os.environ[publish.PROJECT_SETTING]
        self.refused('--also', 'teacher-web', needle=f'{publish.PROJECT_SETTING} is empty')
        os.environ[publish.PROJECT_SETTING] = 'not-a-project'
        self.refused('--also', 'teacher-web', needle='not a Keystone project ID')

    def test_teacher_web_built_for_another_project_is_refused(self):
        os.environ[publish.PROJECT_SETTING] = uuid.uuid4().hex
        self.refused('--also', 'teacher-web', needle='built for the Keystone project')

    def test_teacher_web_record_rules(self):
        for change, needle in (({'commit': '1' * 40}, 'was built from'), ({'clean': False}, 'not clean'),
                               ({'rebuild': False}, 'no-cache rebuild'), ({'release': False}, 'not a release build'),
                               ({'platforms': ['linux/amd64']}, 'platforms')):
            with self.subTest(change=change):
                self.web = {**json.loads((self.root / publish.WEB_OUT / publish.WEB_RECORD).read_text()), **change}
                self.write_web()
                self.refused('--also', 'teacher-web', needle=needle)
        (self.root / publish.WEB_OUT / publish.WEB_RECORD).unlink()
        self.refused('--also', 'teacher-web', needle='build.json is missing')

    def relabel(self, path, entry, revision):
        entry['index'], entry['manifests'] = oci_archive(path, path.stem, revision)
        entry['sha256'] = publish.service_images.file_sha256(path)

    def test_an_archive_without_the_commits_label_is_refused(self):
        # Re-archived and re-recorded, so only the label is wrong.
        for revision, needle in ((None, 'no org.opencontainers.image.revision label'),
                                 ('f' * 40, f'expected {self.head}')):
            with self.subTest(revision=revision):
                self.relabel(self.root / publish.OUT / 'auth.tar', self.record['services']['auth'], revision)
                self.write_record()
                self.refused(needle=needle)
        self.relabel(self.root / publish.OUT / 'auth.tar', self.record['services']['auth'], self.head)
        self.write_record()
        self.relabel(self.root / publish.WEB_OUT / 'image.tar', self.web, 'f' * 40)
        self.write_web()
        self.refused(*self.BOTH, needle='teacher-web linux/amd64')

    def test_a_changed_teacher_web_archive_is_refused(self):
        with open(self.root / publish.WEB_OUT / 'image.tar', 'ab') as handle:
            handle.write(b'\0' * 512)
        self.refused(*self.BOTH, needle='teacher-web: image.tar is not the archive the build recorded')


class Scripted:
    """Stands in for the registry client's opener: records every request instead of sending it,
    and answers from `answer(method, url)` -> (status, headers, body). Nothing touches the network."""

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def open(self, request, timeout=None):
        self.sent.append((request.get_method(), request.full_url, request.get_header('Authorization'),
                          request.data))
        status, headers, body = self.answer(request.get_method(), request.full_url)
        message = email.message.Message()
        for name, value in headers.items():
            message[name] = value
        if status >= 300:
            raise urllib.error.HTTPError(request.full_url, status, 'scripted', message, io.BytesIO(body))
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status, response.headers = status, message
        response.read.return_value = body
        return response


def url_origin(url):
    """(scheme, host, port), written here independently of the script under test."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, (parts.hostname or '').lower(), parts.port or {'https': 443, 'http': 80}.get(parts.scheme)


class TrustedOriginTests(unittest.TestCase):
    """Credentials and blobs go only to the registry's own origin (review of #208 at 4e535a8)."""
    HOST, REPOSITORY = 'ghcr.io', 'nine11-tech/cirrus-auth'
    BLOB = b'synthetic blob bytes'
    BEARER = 'issued-bearer-value-synthetic'

    def client(self, answer, token_urls=(), host=HOST, plain_http=False):
        extra = {'token_urls': token_urls} if token_urls else {}
        client = publish.Registry(host, plain_http=plain_http, login=(USER, KEY), **extra)
        client.opener = Scripted(answer)
        return client

    def registry(self, location=None, realm=None):
        """A registry that wants a bearer from `realm` (default its own /token) and answers uploads
        with `location` (default its own upload URL)."""
        base = f'https://{self.HOST}'
        realm = realm or f'{base}/token'
        location = location or f'/v2/{self.REPOSITORY}/blobs/uploads/synthetic-upload'

        def answer(method, url):
            if url.startswith(realm + '?'):
                return 200, {}, json.dumps({'token': self.BEARER}).encode()
            return {
                'HEAD': (404, {}, b''),
                'POST': (202, {'Location': location}, b''),
                'PUT': (201, {}, b''),
            }[method]

        def challenged(method, url):
            client = holder[0]
            if not url.startswith(realm + '?') and self.REPOSITORY not in client.bearer:
                return 401, {'WWW-Authenticate': f'Bearer realm="{realm}",service="{self.HOST}"'}, b'{}'
            return answer(method, url)

        holder = []
        return holder, challenged

    def push(self, location=None, realm=None, token_urls=()):
        holder, answer = self.registry(location, realm)
        client = self.client(answer, token_urls)
        holder.append(client)
        try:
            client.push_blob(self.REPOSITORY, sha(self.BLOB), self.BLOB)
            return client, None
        except publish.RegistryError as error:
            return client, error

    def assertNothingLeft(self, client, allowed=(), *, blob_sent=False):
        """Every request went to https://ghcr.io or an allowed URL; the blob only when blob_sent."""
        for method, url, authorization, data in client.opener.sent:
            if not (url_origin(url) == ('https', self.HOST, 443) or any(url.startswith(a) for a in allowed)):
                self.fail(f'{method} {url} left the trusted origin (Authorization {authorization!r})')
            if data == self.BLOB and not blob_sent:
                self.fail(f'the blob was sent: {method} {url}')
        sent_blob = any(data == self.BLOB for *_, data in client.opener.sent)
        self.assertEqual(sent_blob, blob_sent)

    def test_the_trusted_path_still_works(self):
        client, error = self.push()
        self.assertIsNone(error)
        realm_calls = [s for s in client.opener.sent if '/token?' in s[1]]
        self.assertEqual(len(realm_calls), 1)
        self.assertTrue(realm_calls[0][1].startswith('https://ghcr.io/token?'))
        self.assertTrue(realm_calls[0][2].startswith('Basic '))
        put = [s for s in client.opener.sent if s[0] == 'PUT']
        self.assertEqual(len(put), 1)
        self.assertTrue(put[0][1].startswith('https://ghcr.io/v2/nine11-tech/cirrus-auth/blobs/uploads/'))
        self.assertEqual(put[0][2], 'Bearer ' + self.BEARER)
        self.assertNothingLeft(client, blob_sent=True)

    def test_a_same_host_http_location_is_refused(self):
        for location in (f'http://{self.HOST}/v2/{self.REPOSITORY}/blobs/uploads/u',
                         f'HTTP://{self.HOST}/v2/{self.REPOSITORY}/blobs/uploads/u',
                         f'http://{self.HOST}:443/v2/{self.REPOSITORY}/blobs/uploads/u'):
            client, error = self.push(location=location)
            self.assertIsNotNone(error, location)
            self.assertIn('not on the registry\'s origin', str(error))
            self.assertFalse([s for s in client.opener.sent if s[0] == 'PUT'], location)
            self.assertNothingLeft(client)

    def test_another_host_port_or_user_in_the_location_is_refused(self):
        for location in ('https://uploads.example.invalid/v2/x/blobs/uploads/u',
                         f'https://{self.HOST}.example.invalid/v2/x/blobs/uploads/u',
                         f'https://{self.HOST}:8443/v2/x/blobs/uploads/u',
                         f'https://someone@{self.HOST}/v2/x/blobs/uploads/u',
                         '//uploads.example.invalid/v2/x/blobs/uploads/u'):
            client, error = self.push(location=location)
            self.assertIsNotNone(error, location)
            self.assertFalse([s for s in client.opener.sent if s[0] == 'PUT'], location)
            self.assertNothingLeft(client)

    def test_a_relative_and_a_same_origin_absolute_location_are_accepted(self):
        for location in (f'/v2/{self.REPOSITORY}/blobs/uploads/u?state=1',
                         f'https://GHCR.io:443/v2/{self.REPOSITORY}/blobs/uploads/u'):
            client, error = self.push(location=location)
            self.assertIsNone(error, location)
            self.assertNothingLeft(client, blob_sent=True)

    def test_a_foreign_bearer_realm_gets_no_credentials(self):
        for realm in ('https://tokens.example.invalid/token', f'https://{self.HOST}.example.invalid/token',
                      f'https://{self.HOST}:8443/token', f'https://someone@{self.HOST}/token',
                      f'https://{self.HOST}/token?extra=1'):
            client, error = self.push(realm=realm)
            self.assertIsNotNone(error, realm)
            self.assertIn('refusing to send credentials', str(error))
            self.assertEqual([s[0] for s in client.opener.sent], ['HEAD'], realm)
            self.assertNothingLeft(client)
            self.assertNotIn(KEY, str(error))

    def test_an_http_realm_gets_no_credentials(self):
        for realm in (f'http://{self.HOST}/token', 'http://tokens.example.invalid/token'):
            client, error = self.push(realm=realm)
            self.assertIsNotNone(error, realm)
            self.assertEqual([s[0] for s in client.opener.sent], ['HEAD'], realm)
            self.assertNothingLeft(client)

    def test_a_token_url_named_explicitly_is_trusted_exactly(self):
        realm = 'https://tokens.example.invalid/token'
        client, error = self.push(realm=realm, token_urls=(realm,))
        self.assertIsNone(error)
        self.assertNothingLeft(client, allowed=(realm + '?',), blob_sent=True)
        client, error = self.push(realm=realm + '2', token_urls=(realm,))
        self.assertIsNotNone(error)
        self.assertNothingLeft(client)

    def test_token_url_option_rules(self):
        self.assertEqual(publish.token_url_problems('https://tokens.example.invalid/token', False), [])
        self.assertEqual(publish.token_url_problems('http://127.0.0.1:5000/token', True), [])
        for url, local in (('http://tokens.example.invalid/token', False), ('http://127.0.0.1:5000/token', False),
                           ('http://tokens.example.invalid/token', True), ('https://u@tokens.example.invalid/t', False),
                           ('ftp://tokens.example.invalid/t', False), ('tokens.example.invalid/t', False)):
            self.assertTrue(publish.token_url_problems(url, local), url)

    def test_no_request_outside_the_origin_even_with_an_explicit_url(self):
        client = self.client(lambda method, url: (200, {}, b''))
        with self.assertRaises(publish.RegistryError):
            client.request('PUT', self.REPOSITORY, '', data=self.BLOB, url='http://ghcr.io/v2/x')
        self.assertEqual(client.opener.sent, [])

    def test_the_loopback_test_mode_still_works(self):
        """Plain HTTP to 127.0.0.1 with --local-registry, bearer realm on the same origin (FakeRegistry)."""
        with FakeRegistry(auth=True) as registry:
            host = registry.registry.split('/')[0]
            client = publish.Registry(host, plain_http=True, login=(USER, KEY))
            self.assertTrue(client.push_blob('nine11-tech/cirrus-auth', sha(self.BLOB), self.BLOB))
            self.assertEqual(registry.blobs[('nine11-tech/cirrus-auth', sha(self.BLOB))], self.BLOB)
        # ... but plain HTTP is never chosen for a registry without --local-registry.
        self.assertEqual(publish.Registry(self.HOST).base, 'https://ghcr.io')
        with self.assertRaises(publish.Refused):
            publish.split_registry('ghcr.io/nine11-tech', True)

    def test_a_foreign_realm_refuses_the_whole_publish_before_any_blob(self):
        """End to end with the in-process registry: its challenge names a realm on another origin."""
        with FakeRegistry(auth=True, realm='http://127.0.0.2:9/token') as registry:
            client = publish.Registry(registry.registry.split('/')[0], plain_http=True, login=(USER, KEY))
            with self.assertRaises(publish.RegistryError) as raised:
                client.push_blob('nine11-tech/cirrus-auth', sha(self.BLOB), self.BLOB)
            self.assertIn('refusing to send credentials', str(raised.exception))
            self.assertEqual([r[0] for r in registry.requests], ['HEAD'])
            self.assertEqual(registry.blobs, {})


class RedactTests(unittest.TestCase):
    def test_a_credential_split_at_the_cut_is_still_redacted(self):
        for login in ((USER, KEY), ('k' * 40, 'synthetic-split-key-' + 'z' * 40)):
            client = publish.Registry('127.0.0.1:1', plain_http=True, login=login)
            client.bearer['r'] = 'Bearer issued-bearer-value-' + 'q' * 30
            for secret in (*login, client.bearer['r'].split(' ', 1)[1]):
                for offset in range(250, 330, 7):
                    body = ('x' * offset + secret + ' trailing').encode()
                    message = str(client.fail('r: put', 400, body))
                    for size in range(8, len(secret) + 1):
                        self.assertNotIn(secret[:size], message, (offset, size))
                    self.assertLessEqual(len(message), 400)


class UnpublishedTests(unittest.TestCase):
    def test_unpublished_manifest_passes_the_pin_rules(self):
        text = unpublished_manifest((ROOT / publish.MANIFEST).read_text(encoding='utf-8'))
        self.assertEqual(pins.check_manifest(tomllib.loads(text)), [])
        for service in publish.SERVICES:
            self.assertEqual(tomllib.loads(text)['images'][f'cirrus-{service}']['placeholder'], placeholder(service))


class PinTests(unittest.TestCase):
    TEXT = unpublished_manifest((ROOT / publish.MANIFEST).read_text(encoding='utf-8'))
    PINNED = {s: f'ghcr.io/nine11-tech/cirrus-{s}:git-0123456789ab@sha256:{str(i) * 64}'
              for i, s in enumerate(publish.SERVICES, 1)}

    def test_pinned_manifest_passes_the_pin_rules(self):
        text, placeholders = publish.pin_manifest(self.TEXT, self.PINNED)
        self.assertEqual(pins.check_manifest(tomllib.loads(text)), [])
        self.assertEqual(sorted(placeholders.values()), sorted(self.PINNED.values()))
        before, after = tomllib.loads(self.TEXT), tomllib.loads(text)
        changed = {k for k in before['images'] if before['images'][k] != after['images'][k]}
        self.assertEqual(changed, {f'cirrus-{s}' for s in publish.SERVICES})
        self.assertEqual({k: v for k, v in before.items() if k != 'images'},
                         {k: v for k, v in after.items() if k != 'images'})

    def test_pinning_again_with_the_same_digest_is_allowed(self):
        text, _ = publish.pin_manifest(self.TEXT, self.PINNED)
        self.assertEqual(publish.pin_manifest(text, self.PINNED)[0], text)

    def test_a_different_digest_is_refused(self):
        text, _ = publish.pin_manifest(self.TEXT, self.PINNED)
        other = dict(self.PINNED, auth=self.PINNED['auth'].replace('1' * 64, 'a' * 64))
        with self.assertRaises(publish.Refused):
            publish.pin_manifest(text, other)


class MakeTests(unittest.TestCase):
    def test_make_targets(self):
        result = subprocess.run(['make', '-n', 'release-service-images', 'COMMIT=' + 'a' * 40], cwd=ROOT,
                                capture_output=True, text=True, check=True)
        lines = [line for line in result.stdout.splitlines() if 'publish_service_images.py' in line or 'service_images.py' in line]
        self.assertIn('--check-source', lines[0])
        self.assertIn('service_images.py --build --rebuild', '\n'.join(lines))
        self.assertTrue(lines[-1].endswith(f'publish_service_images.py --commit "{"a" * 40}"'), lines[-1])

    def dry(self, *args):
        env = {k: v for k, v in os.environ.items() if k not in ('MAKEFLAGS', 'MFLAGS', 'MAKELEVEL', 'VITE_KEYSTONE_PROJECT_ID')}
        return subprocess.run(['make', '-s', '-n', 'release-service-images', 'COMMIT=' + 'a' * 40, *args], cwd=ROOT,
                              env=env, capture_output=True, text=True, check=False)

    def test_the_opt_in(self):
        project = uuid.uuid4().hex
        result = self.dry('ALSO=migrations teacher-web', f'VITE_KEYSTONE_PROJECT_ID={project}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('service_images.py --build --rebuild --also migrations', result.stdout)
        self.assertIn('web_image.py --build --release --rebuild', result.stdout)
        self.assertIn('--also migrations --also teacher-web', ' '.join(result.stdout.split()))
        # The project ID goes through the environment, never into a command line.
        self.assertNotIn(project, result.stdout)
        plain = self.dry()
        self.assertNotIn('--also', plain.stdout)
        self.assertNotIn('web_image.py', plain.stdout)
        missing = self.dry('ALSO=teacher-web')
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('needs VITE_KEYSTONE_PROJECT_ID', missing.stderr)
        unknown = self.dry('ALSO=teacher-web-demo')
        self.assertIn('may name migrations and teacher-web only', unknown.stderr)


if __name__ == '__main__':
    unittest.main()
