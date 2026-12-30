"""S03-24 teacher-web image check, offline: the dist/ rules, the recipe rules, the image config.

`make web-image` builds the image and runs the same dist/ rules on its files, then probes the
running server. These tests use synthetic dist/ folders and copies of the recipe; no Docker.
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('web_image', ROOT / 'scripts/checks/web_image.py')
web = importlib.util.module_from_spec(spec)
spec.loader.exec_module(web)

INDEX = ('<!doctype html><html><head>'
         '<script type="module" crossorigin src="/assets/index-AbC_1.js"></script>'
         '<link rel="stylesheet" crossorigin href="/assets/index-Zz9.css"></head>'
         '<body><div id="root"></div></body></html>')
REST_JS = 'const t=`${e.keystoneBase}/auth/tokens`;fetch(t,{method:"POST"});'
# What the demo entry brings in: MSW's worker registration and its log prefix.
REVISION = '0123456789abcdef0123456789abcdef01234567'
DEMO_JS = 'navigator.serviceWorker.register("/mockServiceWorker.js");console.warn("[MSW] Mocking enabled.");'


class Dist(unittest.TestCase):
    def make(self, files=None):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        base = {'index.html': INDEX, 'assets/index-AbC_1.js': REST_JS, 'assets/index-Zz9.css': 'body{margin:0}'}
        for name, text in {**base, **(files or {})}.items():
            if text is None:
                continue
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding='utf-8')
        return root

    def rejected(self, dist, needle):
        problems = web.dist_problems(dist)
        self.assertTrue(any(needle in p for p in problems), problems)

    def test_rest_build_passes(self):
        self.assertEqual(web.dist_problems(self.make()), [])

    def test_mock_service_worker_file_fails(self):
        self.rejected(self.make({'mockServiceWorker.js': '/* worker */'}), 'the MSW worker script')
        self.rejected(self.make({'assets/mockServiceWorker-1a.js': 'x'}), 'the MSW worker script')

    def test_msw_code_in_a_chunk_fails(self):
        for marker in web.MSW_MARKERS:
            with self.subTest(marker):
                self.rejected(self.make({'assets/demo-9.js': f'x("{marker}")'}), 'contains MSW code')

    def test_demo_build_fails_even_without_the_worker_file(self):
        dist = self.make({'assets/index-AbC_1.js': DEMO_JS})
        self.rejected(dist, 'contains MSW code')
        self.rejected(self.make({'assets/index-AbC_1.js': 'render(App)'}), 'built without VITE_API_MODE=rest')

    def test_only_the_page_and_its_assets(self):
        self.rejected(self.make({'favicon.ico': 'x'}), 'only index.html and assets/<file>')
        self.rejected(self.make({'assets/nested/a.js': 'x'}), 'only index.html and assets/<file>')
        self.rejected(self.make({'assets/index-AbC_1.js.map': '{}'}), 'source maps are not shipped')
        self.rejected(self.make({'index.html': None}), 'no index.html')
        self.rejected(self.make({'assets/index-AbC_1.js': None}), 'no JavaScript under assets/')

    def test_index_must_suit_the_content_security_policy(self):
        inline = INDEX.replace('</head>', '<script>window.x=1</script></head>')
        self.rejected(self.make({'index.html': inline}), 'inline <script>')
        foreign = INDEX.replace('/assets/index-Zz9.css', 'https://cdn.example.invalid/a.css')
        self.rejected(self.make({'index.html': foreign}), 'not a file under /assets/')
        self.rejected(self.make({'assets/index-Zz9.css': None}), 'references /assets/index-Zz9.css')

    def test_symlink_fails(self):
        dist = self.make()
        (dist / 'assets/link.js').symlink_to(dist / 'assets/index-AbC_1.js')
        self.rejected(dist, 'not a regular file')


class Recipe(unittest.TestCase):
    def copy(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        for rel in (web.DOCKERFILE, web.IGNORE, web.NGINX, web.HEADERS, web.MANIFEST):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, root / rel)
        return root

    def rejected(self, rel, old, new, needle):
        root = self.copy()
        text = (root / rel).read_text(encoding='utf-8')
        self.assertIn(old, text, f'{rel} no longer contains {old!r}')
        (root / rel).write_text(text.replace(old, new, 1), encoding='utf-8')
        problems = web.config_problems(root)
        self.assertTrue(any(needle in p for p in problems), problems)

    def test_current_recipe_passes(self):
        self.assertEqual(web.config_problems(ROOT), [])

    def test_bases_are_the_pinned_images(self):
        manifest = (ROOT / web.MANIFEST).read_text(encoding='utf-8')
        node = re.search(r'\[images\.node\]\ncurrent = "[^"]+"\ntarget = "([^"]+)"', manifest)[1]
        self.rejected(web.DOCKERFILE, node, node.replace('24.21.0', '24.20.0'), 'the build stage must be')
        self.rejected(web.DOCKERFILE, 'FROM --platform=$BUILDPLATFORM ', 'FROM ', 'the build stage must be')
        self.rejected(web.DOCKERFILE, '1.30.6-alpine-slim', '1.30.6-alpine', 'the runtime stage must be')

    def test_rest_mode_is_fixed(self):
        self.rejected(web.DOCKERFILE, 'ENV VITE_API_MODE=rest', 'ENV VITE_API_MODE=demo', 'must set ENV VITE_API_MODE=rest')
        self.rejected(web.DOCKERFILE, 'ARG VITE_API_BASE=/api/v1', 'ARG VITE_API_MODE=rest\nARG VITE_API_BASE=/api/v1',
                      'must not be a build argument')
        self.rejected(web.DOCKERFILE, 'ARG VITE_KEYSTONE_PROJECT_ID=\n', 'ARG VITE_KEYSTONE_PROJECT_ID=abc\n',
                      'must have an empty default')
        self.rejected(web.DOCKERFILE, 'RUN npm ci', 'RUN npm install', 'from the lockfile')

    def test_runtime_stage_stays_minimal_and_non_root(self):
        self.rejected(web.DOCKERFILE, 'USER 10001:10001', 'USER 0', 'must end as USER 10001:10001')
        self.rejected(web.DOCKERFILE, '--chown=0:0 /src/apps/web/dist/', '/src/apps/web/dist/', 'must be copied as --chown=0:0')
        self.rejected(web.DOCKERFILE, 'EXPOSE 8080', 'RUN apk add curl\nEXPOSE 8080', 'must not have RUN')
        self.rejected(web.DOCKERFILE, 'EXPOSE 8080', 'ENV VITE_API_BASE=/x\nEXPOSE 8080', 'must not have ENV')
        self.rejected(web.DOCKERFILE, 'ENTRYPOINT ["nginx", "-g", "daemon off;"]',
                      'ENTRYPOINT ["/docker-entrypoint.sh"]', 'must start nginx directly')

    def test_build_context_never_sends_mocks_or_env_files(self):
        self.rejected(web.IGNORE, '!apps/web/src/**', '!apps/web/src/**\n!apps/web/public/**', 'must not send apps/web/public')
        self.rejected(web.IGNORE, '!apps/web/src/**', '!apps/web/src/**\n!tests/fixtures/**', 'must not send tests/')
        self.rejected(web.IGNORE, '**/.env\n', '', 'must exclude **/.env')
        self.rejected(web.IGNORE, '*\n', '', 'must start with "*"')

    def test_server_is_static_and_read_only(self):
        self.rejected(web.NGINX, 'listen 8080;', 'listen 80;', 'must listen on 8080 only')
        self.rejected(web.NGINX, 'pid /tmp/nginx.pid;', 'pid /var/run/nginx.pid;', 'pid must be under /tmp')
        self.rejected(web.NGINX, 'client_body_temp_path /tmp/client_temp;',
                      'client_body_temp_path /var/cache/nginx/client_temp;', 'client_body_temp_path must be under /tmp')
        self.rejected(web.NGINX, 'server_tokens off;', 'server_tokens on;', 'server_tokens must be off')
        self.rejected(web.NGINX, 'try_files $uri =404;', 'try_files $uri =404;\n            proxy_pass http://x;',
                      '"proxy_pass" is not allowed')
        self.rejected(web.NGINX, 'autoindex off;', 'autoindex on;', '"autoindex on" is not allowed')
        self.rejected(web.NGINX, '        location /assets/ {\n            limit_except GET { deny all; }\n',
                      '        location /assets/ {\n', 'must allow GET/HEAD only')
        root = self.copy()
        text = (root / web.NGINX).read_text(encoding='utf-8')
        marker = '        location / {\n            include /etc/nginx/cirrus/security-headers.conf;\n'
        self.assertIn(marker, text)
        (root / web.NGINX).write_text(text.replace(marker, '        location / {\n'), encoding='utf-8')
        self.assertTrue(any('location / must include security-headers.conf' in p for p in web.config_problems(root)))

    def test_content_security_policy_stays_strict(self):
        self.rejected(web.HEADERS, "; worker-src 'none';", "; worker-src 'self';", "lacks \"worker-src 'none'\"")
        self.rejected(web.HEADERS, "script-src 'self'", "script-src 'self' 'unsafe-inline'", 'must not allow unsafe')
        self.rejected(web.HEADERS, "form-action 'none'; ", '', "lacks \"form-action 'none'\"")


class Image(unittest.TestCase):
    GOOD = {'Config': {'User': '10001:10001', 'ExposedPorts': {'8080/tcp': {}},
                       'Entrypoint': ['nginx', '-g', 'daemon off;'], 'Cmd': None,
                       'Env': ['PATH=/usr/bin', 'NGINX_VERSION=1.30.6']}}

    def test_loaded_image_id_accepts_both_docker_stores_and_rejects_foreign_content(self):
        manifest, config = 'sha256:' + 'a' * 64, 'sha256:' + 'b' * 64
        self.assertTrue(web.loaded_image_matches(config, manifest, config))
        self.assertTrue(web.loaded_image_matches(manifest, manifest, config))
        self.assertFalse(web.loaded_image_matches('sha256:' + 'c' * 64, manifest, config))

    def problems(self, **config):
        return web.image_config_problems({'Config': {**self.GOOD['Config'], **config}})

    def test_image_config(self):
        self.assertEqual(self.problems(), [])
        self.assertTrue(any('image user' in p for p in self.problems(User='101')))
        self.assertTrue(any('image user' in p for p in self.problems(User='')))
        self.assertTrue(any('expose 8080' in p for p in self.problems(ExposedPorts={'80/tcp': {}})))
        self.assertTrue(any('entrypoint' in p for p in self.problems(Cmd=['nginx'])))
        leaked = self.problems(Env=['VITE_KEYSTONE_PROJECT_ID=1', 'VITE_API_MODE=rest'])
        self.assertTrue(any('VITE_KEYSTONE_PROJECT_ID, VITE_API_MODE' in p for p in leaked), leaked)

    def test_response_headers(self):
        good = {'content-security-policy': '; '.join(web.CSP_REQUIRED), 'server': 'nginx',
                **web.HEADERS_REQUIRED}
        self.assertEqual(web.header_problems('GET /', good), [])
        self.assertTrue(web.header_problems('GET /', dict(good, server='nginx/1.30.6')))
        self.assertTrue(web.header_problems('GET /', {k: v for k, v in good.items() if k != 'x-content-type-options'}))
        self.assertTrue(web.header_problems('GET /', dict(good, **{'content-security-policy': "default-src 'self'"})))

    def test_oci_digests(self):
        blobs = {}

        def put(doc):
            data = json.dumps(doc).encode()
            digest = 'sha256:' + hashlib.sha256(data).hexdigest()
            blobs[digest] = data
            return digest
        manifests = [{'digest': put({'config': {'digest': f'sha256:{c * 64}'}}), 'platform': {'os': 'linux', 'architecture': a}}
                     for a, c in (('amd64', 'a'), ('arm64', 'b'))]
        index = put({'manifests': manifests})
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        archive = root / 'image.tar'
        with tarfile.open(archive, 'w') as tar:
            for name, data in [('index.json', json.dumps({'manifests': [{'digest': index}]}).encode())] + [
                    (f'blobs/sha256/{d.removeprefix("sha256:")}', b) for d, b in blobs.items()]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        top, found = web.oci_digests(archive)
        self.assertEqual(top, index)
        self.assertEqual(found['linux/arm64'], (manifests[1]['digest'], 'sha256:' + 'b' * 64))


class ProjectId(unittest.TestCase):
    """The Keystone project fixed in the image: optional locally, required for a release."""

    def setUp(self):
        # Generated per run: no project ID, real or synthetic, is committed.
        self.project = uuid.uuid4().hex
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop(web.PROJECT_SETTING, None)

    BAD = ('default', 'ABCDEF0123456789ABCDEF0123456789', 'abc', '0' * 31, '0' * 33,
           '12345678-1234-1234-1234-123456789abc', ' ' + '0' * 32, '0' * 32 + '\n', "0'; touch x; '")

    def test_shape(self):
        self.assertEqual(web.project_id_problems(self.project, release=True), [])
        self.assertEqual(web.project_id_problems(self.project, release=False), [])
        self.assertEqual(web.project_id_problems('', release=False), [])
        self.assertIn('is empty', web.project_id_problems('', release=True)[0])
        for value in self.BAD:
            for release in (True, False):
                with self.subTest(value=value, release=release):
                    self.assertIn('not a Keystone project ID', web.project_id_problems(value, release)[0])

    def builder_reached(self):
        reached = []

        class Builder:
            def __init__(self, root, project_id='', revision=None):
                reached.append(project_id)

            def __enter__(self):
                raise RuntimeError('builder reached')

            def __exit__(self, *_):
                return False
        # A clean checkout, whatever state the tree running the tests is in.
        for patcher in (mock.patch.object(web, 'Builder', Builder),
                        mock.patch.object(web, 'source_state', lambda *_: (REVISION, True))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return reached

    def test_release_build_stops_before_building(self):
        reached = self.builder_reached()
        for value in ('', *self.BAD):
            with self.subTest(value=value):
                problems = web.build(ROOT, project_id=value, release=True)
                self.assertTrue(problems and web.PROJECT_SETTING in problems[0], problems)
        self.assertEqual(reached, [])

    def test_release_build_with_a_project_id_goes_on(self):
        reached = self.builder_reached()
        with self.assertRaisesRegex(RuntimeError, 'builder reached'):
            web.build(ROOT, project_id=self.project, release=True)
        self.assertEqual(reached, [self.project])

    def test_local_build_runs_without_it(self):
        reached = self.builder_reached()
        with self.assertRaisesRegex(RuntimeError, 'builder reached'):
            web.build(ROOT)
        self.assertEqual(reached, [''])
        self.assertTrue(web.build(ROOT, project_id='default'))
        self.assertEqual(reached, [''])

    def test_cli_reads_the_environment(self):
        reached = self.builder_reached()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(web.main(['--build', '--release']), 1)
        self.assertIn('is empty', out.getvalue())
        os.environ[web.PROJECT_SETTING] = 'ABC'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(web.main(['--build']), 1)
        self.assertEqual(reached, [])
        os.environ[web.PROJECT_SETTING] = self.project
        with redirect_stdout(io.StringIO()):
            self.assertEqual(web.main(['--build', '--release']), 2)
        self.assertEqual(reached, [self.project])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            web.main(['--config', '--release'])

    def buildctl_args(self, project_id):
        calls = []

        def docker(*args, **_):
            calls.append(args)
            return mock.Mock(returncode=0, stdout='', stderr='')
        with mock.patch.object(web, 'docker', docker), mock.patch.object(web, 'pinned', lambda *_: 'buildkit'):
            web.Builder(ROOT, project_id).build(['linux/amd64'], 'type=oci,dest=/out/x.tar')
        return calls[-1]

    def test_build_argument_only_when_set(self):
        args = self.buildctl_args(self.project)
        self.assertIn(f'build-arg:{web.PROJECT_SETTING}={self.project}', args)
        self.assertFalse(any(web.PROJECT_SETTING in a for a in self.buildctl_args('')))

    def test_built_javascript_must_contain_it(self):
        dist = Dist.make(self, {'assets/index-AbC_1.js': REST_JS + f'const p="{self.project}";'})
        self.assertEqual(web.dist_problems(dist, self.project), [])
        self.assertEqual(web.dist_problems(dist), [])
        problems = web.dist_problems(Dist.make(self), self.project)
        self.assertTrue(any('no JavaScript contains the project ID' in p for p in problems), problems)

    def recorded_build(self, failing=False, rebuild=True, release=True, state=('f' * 40, True), loaded_id=None):
        """web.build with Docker, BuildKit and the image check replaced: the record logic only."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        out = root / web.OUT
        out.mkdir(parents=True)
        (out / web.RECORD).write_text('{"stale": true}')
        configs = {p: (f'sha256:{"b" * 63}{i}', f'sha256:{"c" * 63}{i}') for i, p in enumerate(web.PLATFORMS)}
        built = self.built = []

        class Builder:
            def __init__(self, root_, project_id='', revision=None):
                self.out, self.image = out, 'buildkit'
                built.append(revision)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def build(self, platforms, output, no_cache=False):
                (out / output.split('dest=/out/')[1].split(',')[0]).write_bytes(b'synthetic archive')

        def docker(*args, **_):
            for platform, (_, config) in configs.items():
                if args[:2] == ('image', 'inspect') and args[-1].endswith(platform[6:]):
                    return mock.Mock(returncode=0, stdout=loaded_id(platform, configs) if loaded_id else config)
            return mock.Mock(returncode=0, stdout='')
        patches = (mock.patch.object(web, 'Builder', Builder), mock.patch.object(web, 'docker', docker),
                   mock.patch.object(web, 'config_problems', lambda *_: []),
                   mock.patch.object(web, 'oci_digests', lambda *_: ('sha256:' + 'a' * 64, configs)),
                   mock.patch.object(web, 'oci_labels', lambda *_: {p: {web.REVISION_LABEL: state[0]} for p in configs}),
                   mock.patch.object(web, 'check_image', lambda *_: ['synthetic failure'] if failing else []),
                   mock.patch.object(web, 'source_state', lambda *_: state))
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        with redirect_stdout(io.StringIO()):
            problems = web.build(root, rebuild=rebuild, project_id=self.project if release else '', release=release)
        record = out / web.RECORD
        return problems, json.loads(record.read_text()) if record.exists() else None

    def test_a_passing_release_build_records_the_project_id(self):
        problems, record = self.recorded_build()
        self.assertEqual(problems, [])
        self.assertEqual(record['project_id'], self.project)
        self.assertEqual((record['commit'], record['clean'], record['release'], record['rebuild']), ('f' * 40, True, True, True))
        self.assertEqual(record['sha256'], 'sha256:' + hashlib.sha256(b'synthetic archive').hexdigest())
        self.assertEqual(record['index'], 'sha256:' + 'a' * 64)
        self.assertEqual((record['revision'], self.built), ('f' * 40, ['f' * 40]))
        self.assertEqual(set(record['manifests']), set(web.PLATFORMS))

    def test_release_record_requires_the_loaded_platform_image(self):
        alternatives = {
            'manifest': lambda platform, pairs: pairs[platform][0],
            'index': lambda *_: 'sha256:' + 'a' * 64,
            'other platform': lambda platform, pairs: next(pair[0] for name, pair in pairs.items() if name != platform),
            'foreign': lambda *_: 'sha256:' + 'd' * 64,
        }
        for source, loaded_id in alternatives.items():
            with self.subTest(source=source):
                problems, record = self.recorded_build(loaded_id=loaded_id)
                if source == 'manifest':
                    self.assertEqual(problems, [])
                    self.assertIsNotNone(record)
                else:
                    self.assertEqual(len(problems), len(web.PLATFORMS))
                    self.assertTrue(all('is not the indexed one' in problem for problem in problems), problems)
                    self.assertIsNone(record)

    def test_no_record_without_a_full_passing_rebuild(self):
        # The stale record is removed first, so a publish never trusts an earlier build.
        self.assertEqual(self.recorded_build(failing=True)[1], None)
        self.assertEqual(self.recorded_build(rebuild=False)[1], None)
        problems, record = self.recorded_build(release=False)
        self.assertEqual((problems, record['release'], record['project_id']), ([], False, ''))

    def test_the_revision_label(self):
        # A release is labelled with the clean checkout's HEAD and refused on a changed tree before
        # anything is built; a local build of a changed tree is built unlabelled, with no record.
        problems, record = self.recorded_build(state=('f' * 40, False))
        self.assertTrue(problems and 'needs a clean checkout' in problems[0], problems)
        self.assertEqual((record, self.built), (None, []))
        problems, record = self.recorded_build(release=False, state=('f' * 40, False))
        self.assertEqual((problems, record, self.built), ([], None, [None]))
        info = {'Config': {'User': web.USER, 'ExposedPorts': {f'{web.PORT}/tcp': {}}, 'Entrypoint': web.ENTRYPOINT}}
        self.assertTrue(any('no org.opencontainers.image.revision' in p for p in web.image_config_problems(info, REVISION)))
        info['Config']['Labels'] = {web.REVISION_LABEL: REVISION}
        self.assertEqual(web.image_config_problems(info, REVISION), [])
        self.assertTrue(web.image_config_problems(info, 'f' * 40))
        self.assertEqual(web.image_config_problems({'Config': {**info['Config'], 'Labels': None}}), [])

    def test_the_label_option(self):
        calls = []

        def docker(*args, **_):
            calls.append(args)
            return mock.Mock(returncode=0, stdout='', stderr='')
        with mock.patch.object(web, 'docker', docker), mock.patch.object(web, 'pinned', lambda *_: 'buildkit'):
            web.Builder(ROOT, '', REVISION).build(['linux/amd64'], 'type=oci,dest=/out/x.tar')
            self.assertIn(f'label:{web.REVISION_LABEL}={REVISION}', calls[-1])
            web.Builder(ROOT).build(['linux/amd64'], 'type=oci,dest=/out/x.tar')
            self.assertFalse(any('label:' in a for a in calls[-1]))
            with self.assertRaises(RuntimeError):
                web.Builder(ROOT, '', REVISION[:12]).build(['linux/amd64'], 'type=oci,dest=/out/x.tar')

    @unittest.skipUnless(shutil.which('make'), 'make is not installed')
    def test_make_targets(self):
        env = {k: v for k, v in os.environ.items() if k not in ('MAKEFLAGS', 'MFLAGS', 'MAKELEVEL')}

        def dry(*args):
            return subprocess.run(['make', '-s', '-n', '-C', str(ROOT), *args], env=env,
                                  capture_output=True, text=True, timeout=60)
        release = dry('web-image-release')
        self.assertNotEqual(release.returncode, 0)
        self.assertIn('required for a release build', release.stderr)
        release = dry('web-image-release', f'{web.PROJECT_SETTING}={self.project}')
        self.assertEqual(release.returncode, 0, release.stderr)
        self.assertIn('web_image.py --build --release', release.stdout)
        local = dry('web-image')
        self.assertEqual(local.returncode, 0, local.stderr)
        self.assertIn('web_image.py --build', local.stdout)
        # The value goes through the environment, never into a shell command line.
        self.assertNotIn(self.project, release.stdout)
        for line in (ROOT / 'Makefile').read_text().splitlines():
            if line.startswith('\t') and '$(VITE_KEYSTONE_PROJECT_ID)' in line:
                self.assertTrue(line.startswith('\t$(if $(VITE_KEYSTONE_PROJECT_ID),,$(error '), line)


class ChartAndGateway(unittest.TestCase):
    def test_chart_matches_the_image(self):
        values = (ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml').read_text(encoding='utf-8')
        block = re.search(r'\n  teacher-web:\n((?:    .*\n|\s*\n)+)', values)[1]
        self.assertIn(f'    port: {web.PORT}\n', block)
        self.assertIn(f'httpGet: {{path: {web.HEALTH_PATH}, port: http}}', block)
        self.assertIn('runAsUser: 10001\n  runAsGroup: 10001\n', values)
        self.assertEqual(web.USER, '10001:10001')

    def test_gateway_routes_every_file_the_dist_check_accepts(self):
        routes = (ROOT / 'infrastructure/kubernetes/gateway/ingressroutes.yaml').read_text(encoding='utf-8')
        self.assertIn(f'PathRegexp(`^/{web.ASSET.pattern}$`)', routes)


if __name__ == '__main__':
    unittest.main()
