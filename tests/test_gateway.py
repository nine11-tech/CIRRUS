"""S03-18 API gateway, offline: manifests and check config in step, probe judging, backend.

The live check (pinned Traefik in front of two backends, in containers) is `make gateway-check`.
"""
import importlib.util
import json
from pathlib import Path
import re
import threading
import tomllib
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
GATEWAY = ROOT / 'infrastructure/kubernetes/gateway'


def load(name):
    spec = importlib.util.spec_from_file_location(f'gateway_{name}', ROOT / f'scripts/gateway/{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe, backend, orchestrator = load('probe'), load('sample_backend'), load('gateway_check')
DYNAMIC = tomllib.loads((GATEWAY / 'check/dynamic.toml').read_text())
STATIC = tomllib.loads((GATEWAY / 'check/traefik.toml').read_text())
INGRESS = (GATEWAY / 'ingress.yaml').read_text()
MIDDLEWARES = (GATEWAY / 'middlewares.yaml').read_text()
TRAEFIK_CONFIG = (GATEWAY / 'traefik-config.yaml').read_text()


def documents(text):
    return [doc for doc in re.split(r'(?m)^---\s*$', text) if 'kind:' in doc]


def contract_prefixes():
    out = {}
    for path in sorted((ROOT / 'contracts/http/v1').glob('*.openapi.json')):
        data = json.loads(path.read_text())
        out[path.name.split('.')[0]] = data['servers'][0]['url']
    return out


def ingress_routes():
    """{service: (path, middlewares annotation)} from ingress.yaml."""
    routes = {}
    for doc in documents(INGRESS):
        middlewares = re.search(r'router\.middlewares:\s*(\S+)', doc)[1]
        for path, service in re.findall(r'- path: (\S+)\s+pathType: Prefix\s+backend:\s+service:\s+name: (cirrus-\S+)', doc):
            routes[service.removeprefix('cirrus-')] = (path, middlewares)  # S03-11 names
    return routes


def middleware(name):
    doc = next(d for d in documents(MIDDLEWARES) if re.search(rf'(?m)^  name: {re.escape(name)}$', d))
    return {key: value for key, value in re.findall(r'(?m)^\s+(\w+): (\S+)$', doc)}


PUBLIC = {'auth', 'students', 'attendance', 'notifications'}


class ManifestsAndCheckConfig(unittest.TestCase):
    def test_public_routes_follow_the_contracts_and_recognition_stays_internal(self):
        prefixes = contract_prefixes()
        self.assertEqual(set(prefixes), PUBLIC | {'recognition'})
        routes = ingress_routes()
        self.assertEqual(set(routes), PUBLIC)
        for service, (path, _) in routes.items():
            self.assertEqual(path, prefixes[service])
        self.assertEqual(len(re.findall(r'port:\s+name: http\b', INGRESS)), len(PUBLIC))
        self.assertNotIn('recognition', INGRESS.replace('Recognition is internal', ''))
        self.assertIn(prefixes['recognition'], probe.UNROUTED)

    def test_check_routers_mirror_the_ingress_with_segment_prefix_matching(self):
        routers = DYNAMIC['http']['routers']
        self.assertEqual(set(routers), PUBLIC)
        for name, (path, _) in ingress_routes().items():
            self.assertEqual(routers[name]['rule'], f'Path(`{path}`) || PathPrefix(`{path}/`)')
            self.assertEqual(routers[name]['middlewares'][0], f'route-{name}')
        self.assertIn('--providers.kubernetesingress.strictprefixmatching=true', TRAEFIK_CONFIG)
        for lookalike in ('/api/v1/authx', '/api/v1/students-admin'):
            self.assertIn(lookalike, probe.UNROUTED)
        self.assertEqual(set(probe.ROUTED.values()), PUBLIC)

    def test_body_limits_agree_and_only_attendance_gets_the_photo_limit(self):
        check = DYNAMIC['http']['middlewares']
        for name, limit in (('api-body-limit', probe.API_LIMIT), ('photo-body-limit', probe.PHOTO_LIMIT)):
            self.assertEqual(int(middleware(name)['maxRequestBodyBytes']), limit)
            self.assertEqual(check[name]['buffering']['maxRequestBodyBytes'], limit)
        for service, (_, annotation) in ingress_routes().items():
            wanted = 'photo-body-limit' if service == 'attendance' else 'api-body-limit'
            self.assertEqual(annotation, f'cirrus-{wanted}@kubernetescrd,cirrus-retry@kubernetescrd')
            self.assertEqual(DYNAMIC['http']['routers'][service]['middlewares'][1:], [wanted, 'retry'])

    def test_retry_and_timeouts_agree(self):
        self.assertEqual(int(middleware('retry')['attempts']),
                         DYNAMIC['http']['middlewares']['retry']['retry']['attempts'])
        responding = STATIC['entryPoints']['web']['transport']['respondingTimeouts']
        for entry_point in ('web', 'websecure'):
            for key, value in responding.items():
                self.assertIn(f'--entryPoints.{entry_point}.transport.respondingTimeouts.{key}={value}',
                              TRAEFIK_CONFIG)
        transport = middleware('api-transport')
        check = DYNAMIC['http']['serversTransports']['api-transport']['forwardingTimeouts']
        self.assertEqual(transport['responseHeaderTimeout'], '30s')
        self.assertEqual(check['responseHeaderTimeout'], f'{probe.RESPONSE_TIMEOUT:g}s')

    def test_pool_is_health_checked_on_the_backend_health_path(self):
        pool = DYNAMIC['http']['services']['sample']['loadBalancer']
        self.assertEqual([s['url'] for s in pool['servers']], ['http://backend-a:8080', 'http://backend-b:8080'])
        self.assertEqual(pool['healthCheck']['path'], '/healthz')
        # The rejoin bound (probe --within 3 s) assumes a 1 s check; a slower one is caught only
        # by chance live, so it is pinned here.
        self.assertEqual(pool['healthCheck']['interval'], '1s')

    def test_traefik_image_is_pinned_and_matches_the_k3s_bundle(self):
        ref = orchestrator.image('traefik')
        self.assertRegex(ref, r'^traefik:v3\.7\.15@sha256:[0-9a-f]{64}$')
        self.assertIn('Traefik v3.7.15', TRAEFIK_CONFIG)

    def test_manifests_name_no_image_and_no_latest(self):
        for text in (INGRESS, MIDDLEWARES, TRAEFIK_CONFIG):
            self.assertNotRegex(text, r'(?m)^\s*image:')
            self.assertNotIn(':latest', text)


class Judging(unittest.TestCase):
    def test_distribution(self):
        counts, problems = probe.judge_distribution(['a', 'b'] * 100)
        self.assertEqual((counts, problems), ({'a': 100, 'b': 100}, []))
        _, problems = probe.judge_distribution(['a'] * 150 + ['b'] * 50)
        self.assertTrue(any('backend a got 150/200' in p for p in problems))
        _, problems = probe.judge_distribution(['a', 'b'] * 99 + [None, None])
        self.assertIn('2 of 200 requests failed', problems)
        _, problems = probe.judge_distribution(['a'] * 200)
        self.assertTrue(any('backend b got 0/200' in p for p in problems))

    @staticmethod
    def load(before=100, gap=(), after=150, step=0.05):
        records, t = [], 0.0
        for i in range(before):
            records.append((t, 'ab'[i % 2]))
            t += step
        for answer in gap:
            records.append((t, answer))
            t += step
        for _ in range(after):
            records.append((t, 'a'))
            t += step
        return records

    def test_failover_passes_with_a_short_bounded_gap(self):
        summary, problems = probe.judge_failover(self.load(gap=[None, None, 'a', None]))
        self.assertEqual(problems, [])
        self.assertEqual(summary['failures'], 3)
        self.assertAlmostEqual(summary['failover_window_s'], 0.2, places=3)

    def test_failover_without_failures_passes(self):
        self.assertEqual(probe.judge_failover(self.load())[1], [])

    def test_failover_window_failure_count_tail_and_precondition(self):
        long_gap = [None] + ['a'] * 120 + [None]
        self.assertTrue(any('continued' in p for p in probe.judge_failover(self.load(gap=long_gap))[1]))
        self.assertTrue(any('21 failed' in p for p in probe.judge_failover(self.load(gap=[None] * 21))[1]))
        self.assertTrue(any('only 10 requests' in p for p in probe.judge_failover(self.load(after=10))[1]))
        late_b = self.load() + [(99.0, 'b')] + [(100 + i, 'a') for i in range(120)]
        self.assertEqual(probe.judge_failover(late_b)[1], [])  # The stop is located from traffic.
        never = [(i * 0.05, 'a') for i in range(300)]
        self.assertIn('never answered', probe.judge_failover(never)[1][0])
        early = [(0.0, None)] + self.load()[1:]
        self.assertTrue(any('both backends were up' in p for p in probe.judge_failover(early)[1]))

    def test_rejoin(self):
        self.assertEqual(probe.judge_rejoin(1.2, 3, 0, 30), [])
        self.assertIn('no traffic', probe.judge_rejoin(None, 3, 0, 30)[0])
        self.assertIn('rejoined 4.50 s after it was up', probe.judge_rejoin(4.5, 3, 0, 30)[0])
        self.assertIn('1 requests failed', probe.judge_rejoin(1.2, 3, 1, 30)[0])
        self.assertIn('never left the pool', probe.judge_rejoin(0.1, 3, 0, 0)[0])

    def result(self, expect, status, data=None, raw='', seconds=0.1):
        return {'case': 'c', 'expect': expect, 'status': status, 'data': data, 'raw': raw, 'seconds': seconds}

    def test_routing(self):
        good = {'instance': 'a', 'route': 'auth', 'path': '/api/v1/auth/me', 'body_bytes': 0}
        expect = {'status': 200, 'route': 'auth', 'path': '/api/v1/auth/me'}
        self.assertEqual(probe.judge_routing([self.result(expect, 200, good)]), [])
        wrong = dict(good, route='students')
        self.assertIn("route='students'", probe.judge_routing([self.result(expect, 200, wrong)])[0])
        self.assertIn('HTTP 200, expected 404', probe.judge_routing([self.result({'status': 404}, 200, good)])[0])
        from_backend = probe.judge_routing([self.result({'status': 404}, 404, {'instance': 'b'})])
        self.assertIn('came from backend b', from_backend[0])
        slow = {'status': 504, 'seconds': (4.5, 12)}
        self.assertEqual(probe.judge_routing([self.result(slow, 504, seconds=5.0)]), [])
        self.assertIn('answered in 0.10 s', probe.judge_routing([self.result(slow, 504)])[0])

    def test_routing_cases_cover_limits_timeout_and_every_unrouted_path(self):
        cases = {case: (path, size, expect) for case, _, path, size, expect in probe.routing_cases()}
        unrouted = {path for path, _, expect in cases.values() if expect['status'] == 404}
        self.assertEqual(unrouted, set(probe.UNROUTED))
        refused = [size for _, size, expect in cases.values() if expect['status'] == 413]
        self.assertEqual(sorted(refused), [-(probe.PHOTO_LIMIT + 1), -(probe.API_LIMIT + 1)])
        accepted = [size for _, size, expect in cases.values() if expect.get('body_bytes')]
        self.assertIn(probe.PHOTO_LIMIT, accepted)
        self.assertIn(probe.API_LIMIT, accepted)
        self.assertTrue(any(expect['status'] == 504 for _, _, expect in cases.values()))


class SampleBackend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = backend.make_server('a', host='127.0.0.1', port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path, data=None, headers=None):
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())

    def test_identity_path_route_and_body(self):
        status, body = self.get('/api/v1/auth/me', headers={'X-Cirrus-Route': 'auth'})
        self.assertEqual((status, body['instance'], body['path'], body['route']), (200, 'a', '/api/v1/auth/me', 'auth'))
        status, body = self.get('/api/v1/attendance/sessions/s/photos', data=b'x' * 70000)
        self.assertEqual((body['method'], body['body_bytes']), ('POST', 70000))

    def test_health_and_bad_sleep(self):
        self.assertEqual(self.get('/healthz'), (200, {'instance': 'a', 'status': 'ok'}))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.get('/api/v1/auth/me?sleep=soon')
        self.assertEqual(caught.exception.code, 400)


class Orchestrator(unittest.TestCase):
    def test_cleanup_runs_after_a_failed_start_and_removes_only_its_own(self):
        calls = []

        def fake(*args, check=True, timeout=120):
            calls.append(args)
            if args[:2] == ('run', '-d') and any('backend-b' in a for a in args):
                raise RuntimeError('docker run failed: boom')
            return mock.Mock(returncode=0, stdout='29.0\n', stderr='')

        with mock.patch.object(orchestrator, 'docker', side_effect=fake), \
                mock.patch('builtins.print'):
            self.assertEqual(orchestrator.main(), 1)
        removed = [a[2] for a in calls if a[:2] == ('rm', '-f')]
        self.assertEqual(len(removed), 2)
        prefix = removed[0].rsplit('-backend', 1)[0]
        self.assertRegex(prefix, r'^cirrus-gw-[0-9a-f]{10}$')
        self.assertEqual(sorted(removed), [f'{prefix}-backend-a', f'{prefix}-backend-b'])
        self.assertIn(('network', 'rm', f'{prefix}-net'), calls)
        self.assertIn(('network', 'create', '--internal', f'{prefix}-net'), calls)

    def test_containers_are_hardened(self):
        for flag in ('--read-only', 'ALL', 'no-new-privileges:true', '65534:65534'):
            self.assertIn(flag, orchestrator.HARDENED)

    def test_no_docker_is_a_failure_not_a_skip(self):
        with mock.patch.object(orchestrator, 'docker', side_effect=OSError('no docker')), \
                mock.patch('builtins.print'):
            self.assertEqual(orchestrator.main(), 2)


if __name__ == '__main__':
    unittest.main()
