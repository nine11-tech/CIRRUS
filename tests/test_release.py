"""S04-01 release and rollback: offline, with a fake registry and the stub target.

The fake registry is an in-process HTTP server that speaks the part of the registry API the
release script reads (manifests and blobs by digest). Images are synthetic: a config with a
revision label, a manifest and an index, each addressed by the SHA-256 of its bytes. Git runs
on a throwaway repository. No Docker and no network beyond 127.0.0.1.
"""
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/release/release.py'
spec = importlib.util.spec_from_file_location('cirrus_release', SCRIPT)
rel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rel)

OCI_INDEX = 'application/vnd.oci.image.index.v1+json'
OCI_MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
GIT_ENV = {'GIT_AUTHOR_NAME': 'Synthetic', 'GIT_AUTHOR_EMAIL': 'synthetic@example.invalid',
           'GIT_COMMITTER_NAME': 'Synthetic', 'GIT_COMMITTER_EMAIL': 'synthetic@example.invalid',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}


def digest_of(body):
    return 'sha256:' + hashlib.sha256(body).hexdigest()


class FakeRegistry:
    """Serves /v2/<repo>/manifests/<digest> and /v2/<repo>/blobs/<digest> from a dict."""

    def __init__(self):
        self.objects = {}  # (repository, kind, digest) -> (body, content type)
        registry = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parts = self.path.split('/')
                # /v2/<repository...>/<manifests|blobs>/<digest>
                key = ('/'.join(parts[2:-2]), parts[-2], parts[-1])
                found = registry.objects.get(key)
                if parts[:2] != ['', 'v2'] or found is None:
                    self.send_error(404)
                    return
                body, content_type = found
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def put(self, repository, kind, body, content_type, digest=None):
        digest = digest or digest_of(body)
        self.objects[(repository, kind, digest)] = (body, content_type)
        return digest

    def publish(self, repository, revision, platforms=('amd64', 'arm64'), index=True, extra=''):
        """Push a synthetic image; return its digest (an index unless index=False)."""
        children = []
        for arch in platforms:
            labels = {} if revision is None else {rel.REVISION_LABEL: revision}
            config = json.dumps({'architecture': arch, 'os': 'linux', 'config': {'Labels': labels},
                                 'extra': extra}, sort_keys=True).encode()
            config_digest = self.put(repository, 'blobs', config, 'application/octet-stream')
            manifest = json.dumps({'schemaVersion': 2, 'mediaType': OCI_MANIFEST,
                                   'config': {'mediaType': 'application/vnd.oci.image.config.v1+json',
                                              'digest': config_digest, 'size': len(config)},
                                   'layers': []}, sort_keys=True).encode()
            children.append((arch, self.put(repository, 'manifests', manifest, OCI_MANIFEST), len(manifest)))
        if not index:
            return children[0][1]
        listing = [{'mediaType': OCI_MANIFEST, 'digest': d, 'size': n,
                    'platform': {'os': 'linux', 'architecture': a}} for a, d, n in children]
        # An attestation entry, as BuildKit adds: it has no platform and must be skipped.
        listing.append({'mediaType': OCI_MANIFEST, 'digest': 'sha256:' + 'a' * 64, 'size': 1,
                        'platform': {'os': 'unknown', 'architecture': 'unknown'}})
        body = json.dumps({'schemaVersion': 2, 'mediaType': OCI_INDEX, 'manifests': listing},
                          sort_keys=True).encode()
        return self.put(repository, 'manifests', body, OCI_INDEX)


class ReleaseTests(unittest.TestCase):
    REPOSITORY = 'cirrus/sample'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.registry = FakeRegistry()
        self.addCleanup(self.registry.close)
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        (self.repo / 'app.py').write_text('print("v1")\n')
        self.commit('first')
        self.history = rel.History(self.tmp / 'state')
        self.target = rel.StubTarget(self.tmp / 'target')

    # --- helpers ----------------------------------------------------------------------------

    def git(self, *args):
        result = subprocess.run(['git', '-C', str(self.repo), *args], capture_output=True, text=True,
                                env=dict(os.environ, **GIT_ENV), check=True)
        return result.stdout.strip()

    def commit(self, message, change=None):
        if change:
            (self.repo / 'app.py').write_text(change)
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def head(self):
        return self.git('rev-parse', 'HEAD')

    def image(self, tag, revision=None, **options):
        digest = self.registry.publish(self.REPOSITORY, self.head() if revision is None else revision,
                                       extra=tag, **options)
        return f'localhost/{self.REPOSITORY}:{tag}@{digest}', digest

    def release(self, image, service='notifications'):
        return rel.release(service, image, self.repo, self.history, self.target, self.registry.url)

    def rollback(self, service='notifications'):
        return rel.rollback(service, self.history, self.target, self.registry.url)

    def assertRefused(self, text, call, *args):
        before = (self.history.records(), self.target.deployed('notifications'))
        with self.assertRaises(rel.Refused) as caught:
            call(*args)
        self.assertIn(text, str(caught.exception))
        self.assertEqual((self.history.records(), self.target.deployed('notifications')), before,
                         'a refused call must change nothing')

    def two_releases(self):
        first, first_digest = self.image('1')
        commit_one = self.head()
        self.release(first)
        commit_two = self.commit('second', 'print("v2")\n')
        second, second_digest = self.image('2')
        self.release(second)
        return (first, first_digest, commit_one), (second, second_digest, commit_two)

    # --- the release record -----------------------------------------------------------------

    def test_release_records_commit_and_digest_and_deploys_it(self):
        image, digest = self.image('1')
        record = self.release(image)
        self.assertEqual(record['action'], 'release')
        self.assertEqual(record['commit'], self.head())
        self.assertRegex(record['commit'], r'^[0-9a-f]{40}$')
        self.assertEqual(record['digest'], digest)
        self.assertEqual(record['image'], image)
        self.assertIsNone(record['previous'])
        self.assertEqual(self.history.records(), [record])
        self.assertEqual(self.target.deployed('notifications'), image)
        overlay = json.loads((self.tmp / 'state/values-release.json').read_text())
        self.assertEqual(overlay, {'services': {'notifications': {'image': image}}})

    def test_single_platform_manifest_is_accepted(self):
        image, digest = self.image('1', index=False)
        self.assertEqual(self.release(image)['digest'], digest)

    def test_second_release_then_rollback_restores_previous_digest(self):
        (first, first_digest, commit_one), (second, second_digest, commit_two) = self.two_releases()
        self.assertNotEqual(first_digest, second_digest)
        self.assertEqual(self.target.deployed('notifications'), second)
        self.assertEqual(self.history.current('notifications')['previous'], 1)

        record = self.rollback()
        self.assertEqual(record['action'], 'rollback')
        self.assertEqual(record['digest'], first_digest)
        self.assertEqual(record['commit'], commit_one)
        self.assertEqual((record['restores'], record['replaces']), (1, 2))
        self.assertEqual(self.target.deployed('notifications'), first)
        overlay = json.loads((self.tmp / 'state/values-release.json').read_text())
        self.assertEqual(overlay['services']['notifications']['image'], first)
        # The history only grows: both releases are still there.
        self.assertEqual([r['digest'] for r in self.history.records()],
                         [first_digest, second_digest, first_digest])
        # The first release had no previous one, so a second rollback is refused.
        self.assertRefused('no previous release', self.rollback)

    def test_rollback_walks_back_one_release_at_a_time(self):
        self.two_releases()
        self.commit('third', 'print("v3")\n')
        third, _ = self.image('3')
        self.release(third)
        self.assertEqual(self.rollback()['restores'], 2)
        self.assertEqual(self.rollback()['restores'], 1)

    def test_services_have_separate_histories(self):
        image, _ = self.image('1')
        self.release(image, 'auth')
        self.assertRefused('nothing has been released', self.rollback)
        self.release(image)
        self.assertEqual(self.target.deployed('auth'), image)

    # --- refusals ---------------------------------------------------------------------------

    def test_unknown_digest_is_refused(self):
        image = f'localhost/{self.REPOSITORY}:1@sha256:' + 'b' * 64
        self.assertRefused('does not have it (404)', self.release, image)

    def test_tag_without_digest_is_refused(self):
        self.assertRefused('a tag alone is not a release', self.release, f'localhost/{self.REPOSITORY}:1')

    def test_bad_digest_forms_are_refused(self):
        for image in (f'localhost/{self.REPOSITORY}:1@sha256:' + 'B' * 64,
                      f'localhost/{self.REPOSITORY}:1@sha256:' + 'b' * 63,
                      f'localhost/{self.REPOSITORY}@sha256:' + 'b' * 64):
            with self.subTest(image=image):
                self.assertRefused('must be name:tag@sha256', self.release, image)

    def test_latest_and_placeholder_are_refused(self):
        _, digest = self.image('1')
        self.assertRefused('floating tag', self.release, f'localhost/{self.REPOSITORY}:latest@{digest}')
        self.assertRefused('placeholder digest', self.release,
                           f'localhost/{self.REPOSITORY}:1@{rel.PLACEHOLDER_DIGEST}')

    def test_dirty_tree_is_refused(self):
        image, _ = self.image('1')
        (self.repo / 'app.py').write_text('print("edited")\n')
        self.assertRefused('not clean', self.release, image)
        self.git('checkout', '--', 'app.py')
        (self.repo / 'untracked.txt').write_text('new\n')
        self.assertRefused('not clean', self.release, image)

    def test_not_a_git_repository_is_refused(self):
        image, _ = self.image('1')
        self.repo = self.tmp / 'empty'
        self.repo.mkdir()
        self.assertRefused('failed in', self.release, image)

    def test_image_from_another_commit_is_refused(self):
        image, _ = self.image('1')
        self.commit('later')
        self.assertRefused('not from commit', self.release, image)

    def test_image_without_revision_label_is_refused(self):
        digest = self.registry.publish(self.REPOSITORY, None)
        self.assertRefused('not from commit', self.release, f'localhost/{self.REPOSITORY}:1@{digest}')

    def test_one_platform_from_another_commit_is_refused(self):
        _, good = self.image('1')
        index = json.loads(self.registry.objects[(self.REPOSITORY, 'manifests', good)][0])
        _, other = self.image('x', revision='f' * 40, index=False, platforms=('arm64',))
        index['manifests'][1]['digest'] = other
        digest = self.registry.put(self.REPOSITORY, 'manifests',
                                   json.dumps(index).encode(), OCI_INDEX)
        self.assertRefused('f' * 40, self.release, f'localhost/{self.REPOSITORY}:1@{digest}')

    def test_content_that_does_not_match_its_digest_is_refused(self):
        _, digest = self.image('1', index=False)
        body, content_type = self.registry.objects[(self.REPOSITORY, 'manifests', digest)]
        self.registry.objects[(self.REPOSITORY, 'manifests', digest)] = (body + b' ', content_type)
        self.assertRefused('content hashes to', self.release, f'localhost/{self.REPOSITORY}:1@{digest}')

    def test_tampered_config_blob_is_refused(self):
        _, digest = self.image('1', index=False)
        manifest = json.loads(self.registry.objects[(self.REPOSITORY, 'manifests', digest)][0])
        key = (self.REPOSITORY, 'blobs', manifest['config']['digest'])
        body, content_type = self.registry.objects[key]
        self.registry.objects[key] = (body.replace(self.head().encode(), b'0' * 40), content_type)
        self.assertRefused('content hashes to', self.release, f'localhost/{self.REPOSITORY}:1@{digest}')

    def test_unreachable_registry_is_refused(self):
        image, _ = self.image('1')
        url = self.registry.url
        self.registry.close()
        with self.assertRaises(rel.Refused) as caught:
            rel.release('notifications', image, self.repo, self.history, self.target, url)
        self.assertIn('unreachable', str(caught.exception))

    def test_unknown_service_is_refused(self):
        image, _ = self.image('1')
        self.assertRefused('is not one of', self.release, image, 'billing')

    def test_same_digest_twice_is_refused(self):
        image, _ = self.image('1')
        self.release(image)
        self.assertRefused('already the deployed release', self.release, image)

    def test_target_drift_is_refused(self):
        self.two_releases()
        self.target.apply('notifications', f'localhost/{self.REPOSITORY}:hand@sha256:' + 'c' * 64)
        self.assertRefused('outside this script', self.rollback)
        self.commit('third')
        third, _ = self.image('3')
        self.assertRefused('outside this script', self.release, third)

    def test_target_that_does_not_take_the_image_is_not_recorded(self):
        class Ignoring(rel.StubTarget):
            def apply(self, service, image):
                pass
        self.target = Ignoring(self.tmp / 'target')
        image, _ = self.image('1')
        self.assertRefused('did not take', self.release, image)

    def test_rollback_to_a_digest_the_registry_lost_is_refused(self):
        (_, first_digest, _), _ = self.two_releases()
        del self.registry.objects[(self.REPOSITORY, 'manifests', first_digest)]
        self.assertRefused('does not have it (404)', self.rollback)

    def test_parse_image_hosts(self):
        self.assertEqual(rel.parse_image('ghcr.io/nine11-tech/cirrus-auth:1.0@sha256:' + 'd' * 64)[:2],
                         ('ghcr.io', 'nine11-tech/cirrus-auth'))
        self.assertEqual(rel.parse_image('python:3.12@sha256:' + 'd' * 64)[:2],
                         ('registry-1.docker.io', 'library/python'))
        self.assertEqual(rel.registry_base('ghcr.io'), 'https://ghcr.io')
        self.assertEqual(rel.registry_base('localhost'), 'http://localhost')

    def test_registry_ports_are_refused_like_the_chart(self):
        """Review on #128: the chart's image pattern has no port, so refuse it with the reason."""
        for ref in ('localhost:5000/cirrus/sample:1@sha256:' + 'd' * 64,
                    'registry.example.test:5000/cirrus/sample:1@sha256:' + 'd' * 64):
            with self.subTest(ref=ref):
                self.assertRefused('registry port', self.release, ref)

    # --- overlapping commands -----------------------------------------------------------------

    def test_overlapping_releases_keep_the_predecessor_chain(self):
        """Review on #128: B must not read the state while A is between its drift check and its
        append. B starts while A is paused inside that window; with the lock, B waits."""
        first, _ = self.image('1')
        second, _ = self.image('2')
        a_inside, b_inside = threading.Event(), threading.Event()
        real_check = rel.check_drift

        def check_drift(history, target, service):
            current = real_check(history, target, service)
            if threading.current_thread().name == 'A':
                a_inside.set()
                b_inside.wait(1.0)  # gives B every chance to overtake; the lock must stop it
            else:
                b_inside.set()
            return current
        errors = []

        def run(image):
            try:
                self.release(image)
            except Exception as error:  # surfaced below
                errors.append(error)
        with mock.patch.object(rel, 'check_drift', check_drift):
            a = threading.Thread(target=run, args=(first,), name='A')
            a.start()
            self.assertTrue(a_inside.wait(5))
            b = threading.Thread(target=run, args=(second,), name='B')
            b.start()
            a.join(10)
            b.join(10)
        self.assertEqual(errors, [])
        chain = [(r['seq'], r['previous'], r['image']) for r in self.history.records()]
        self.assertEqual(chain, [(1, None, first), (2, 1, second)])
        self.assertEqual(self.rollback()['image'], first)

    def test_the_lock_is_held_across_processes(self):
        self.history.state.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen([sys.executable, '-c', (
            'import fcntl, sys, time\n'
            'h = open(sys.argv[1], "a"); fcntl.flock(h, fcntl.LOCK_EX); print("held", flush=True)\n'
            'time.sleep(1.0)'), str(self.history.state / 'release.lock')], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.assertEqual(holder.stdout.readline().strip(), 'held')
        image, _ = self.image('1')
        started = time.monotonic()
        self.release(image)
        self.assertGreaterEqual(time.monotonic() - started, 0.5)  # it waited for the other process
        holder.stdout.close()

    # --- the command line -------------------------------------------------------------------

    def test_command_line_release_rollback_history(self):
        first, first_digest = self.image('1')
        common = ['--repo', str(self.repo), '--state', str(self.tmp / 'state'),
                  '--target', str(self.tmp / 'target'), '--registry-url', self.registry.url]

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                status = rel.main([*args, *common])
            return status, out.getvalue(), err.getvalue()

        self.assertEqual(run('release', '--service', 'notifications', '--image', first)[0], 0)
        self.commit('second')
        second, _ = self.image('2')
        self.assertEqual(run('release', '--service', 'notifications', '--image', second)[0], 0)
        status, out, _ = run('rollback', '--service', 'notifications')
        self.assertEqual((status, json.loads(out)['digest']), (0, first_digest))
        status, _, err = run('rollback', '--service', 'notifications')
        self.assertEqual(status, 1)
        self.assertIn('REFUSED: ', err)
        status, out, _ = run('history', '--service', 'notifications')
        self.assertEqual([json.loads(line)['action'] for line in out.splitlines()],
                         ['release', 'release', 'rollback'])

    def test_script_runs_standalone(self):
        result = subprocess.run([sys.executable, str(SCRIPT), 'history', '--state', str(self.tmp / 'none')],
                                capture_output=True, text=True, check=False)
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)


if __name__ == '__main__':
    unittest.main()
