"""S03-18 API gateway, offline: manifests and check config in step, probe judging, backend.

The live check (pinned Traefik in front of two backends, in containers) is `make gateway-check`.
"""
import importlib.util
import json
from copy import deepcopy
from pathlib import Path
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
manifests = load('manifests')
INGRESS, MIDDLEWARES, HELM = (manifests.load(n) for n in ('ingress.yaml', 'middlewares.yaml', 'traefik-config.yaml'))
ROUTES = manifests.load('ingressroutes.yaml')
DYNAMIC = tomllib.loads((GATEWAY / 'check/dynamic.toml').read_text())
STATIC = tomllib.loads((GATEWAY / 'check/traefik.toml').read_text())
PREFIXES = manifests.contract_prefixes()


def k8s_problems(ingress=None, middlewares=None, helm=None, routes=None):
    return manifests.kubernetes_problems(ingress or INGRESS, middlewares or MIDDLEWARES, helm or HELM, PREFIXES,
                                         ROUTES if routes is None else routes)


def attendance_constant(module, name):
    return manifests.service_constant(ROOT / f'services/attendance/{module}.py', name)


def find(docs, kind, name):
    return next(d for d in docs if d['kind'] == kind and d['metadata']['name'] == name)


class ManifestsAndCheckConfig(unittest.TestCase):
    def test_current_files_pass(self):
        self.assertEqual(manifests.problems(), [])

    def test_public_routes_follow_the_contracts_and_recognition_is_read_only(self):
        self.assertEqual(set(PREFIXES), set(manifests.PUBLIC) | {'recognition'})
        routed = {p['path'] for d in INGRESS for r in d['spec']['rules'] for p in r['http']['paths']}
        self.assertEqual(routed, {PREFIXES[s] for s in manifests.PUBLIC})
        self.assertIn(PREFIXES['recognition'], probe.UNROUTED)
        self.assertEqual(set(probe.ROUTED.values()), set(manifests.PUBLIC) | {'recognition', 'teacher-web'})
        for lookalike in ('/api/v1/authx', '/api/v1/students-admin', '/api/v1/recognition/jobsx'):
            self.assertIn(lookalike, probe.UNROUTED)
        self.assertIn(('POST', PREFIXES['recognition'] + '/jobs'), probe.WRONG_METHOD)

    def test_recognition_routes_are_the_contract_get_operations(self):
        contract = json.loads((ROOT / 'contracts/http/v1/recognition.openapi.json').read_text())
        gets = {path for path, ops in contract['paths'].items() if 'get' in ops}
        self.assertEqual(gets, {'/jobs', '/jobs/{job_id}', '/results/{result_id}'})
        self.assertTrue(contract['paths']['/jobs']['post']['x-authorization']['service_only'])
        routed = {p[len(PREFIXES['recognition']):] for p, r in probe.ROUTED.items() if r == 'recognition'}
        self.assertEqual(routed, {'/jobs', '/jobs/j-1', '/results/r-1', '/jobs/' + 'J' * 64})

    def test_recognition_id_segment_is_the_contract_id(self):
        import re
        segment = manifests.id_segment()
        self.assertEqual(segment, '[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
        contract = re.compile(json.loads((ROOT / 'contracts/common/v1.json').read_text())['$defs']['Id']['pattern'])
        for value in ('j-1', 'J' * 64, 'a_b', '-j', 'j.1', 'J' * 65, '', 'a/b'):
            self.assertEqual(bool(re.fullmatch(segment, value)), bool(contract.match(value)), value)
        with mock.patch.object(manifests, 'COMMON', ROOT / 'tests/fixtures/gateway-id-unexpected.json'):
            with self.assertRaises(ValueError):
                manifests.id_segment()

    def test_teacher_web_route_serves_only_the_image_files(self):
        route = find(ROUTES, 'IngressRoute', 'cirrus-teacher-web')['spec']['routes'][0]
        self.assertEqual(route['match'], "(Method(`GET`) || Method(`HEAD`)) && (Path(`/`) || Path(`/index.html`) "
                                         "|| PathRegexp(`^/assets/[A-Za-z0-9][A-Za-z0-9._-]*$`))")
        self.assertEqual(route['services'], [{'name': 'cirrus-teacher-web', 'port': 'http',
                                              'serversTransport': 'api-transport'}])
        # The API routes are unchanged: nothing under /api or /identity reaches the UI.
        web = {p for p, r in probe.ROUTED.items() if r == 'teacher-web'}
        self.assertTrue(all(not p.startswith(('/api', '/identity')) for p in web))
        # The routed files are exactly the layout the image check accepts (web_image.ASSET).
        for path in web:
            self.assertTrue(path in ('/', '/index.html') or manifests.web_image.ASSET.fullmatch(path[1:]), path)
        for path in ('/mockServiceWorker.js', '/assets/a/b.js', '/assets/', '/.env', '/healthz'):
            self.assertIn(path, probe.UNROUTED)
            self.assertFalse(manifests.web_image.ASSET.fullmatch(path[1:]), path)
        self.assertIn(('POST', '/'), probe.WRONG_METHOD)

    def test_identity_route_is_the_token_path_with_post_and_delete_only(self):
        route = find(ROUTES, 'IngressRoute', 'cirrus-identity')['spec']['routes'][0]
        self.assertEqual(route['match'], "(Method(`POST`) || Method(`DELETE`)) && Path(`/identity/v3/auth/tokens`)")
        service = route['services'][0]
        self.assertEqual((service['scheme'], service['serversTransport']), ('https', 'keystone-transport'))
        transport = find(MIDDLEWARES, 'ServersTransport', 'keystone-transport')['spec']
        self.assertNotIn('insecureSkipVerify', transport)
        self.assertEqual(transport['rootCAs'], [{'configMap': 'cirrus-keystone-ca'}])
        self.assertIn(('GET', probe.IDENTITY_PATH), [('GET', p) for p in probe.UNROUTED])
        self.assertIn(('HEAD', probe.IDENTITY_PATH), probe.WRONG_METHOD)

    def test_photo_limit_is_the_upload_endpoint_limit(self):
        photo, overhead = attendance_constant('http', 'MAX_PHOTO_BYTES'), attendance_constant('photos', 'MAX_MULTIPART_OVERHEAD')
        self.assertEqual((photo, overhead), (10 * 1048576, 64 * 1024))
        self.assertEqual(manifests.LIMITS['photo-body-limit'], photo + overhead)
        self.assertEqual(find(MIDDLEWARES, 'Middleware', 'photo-body-limit')['spec']['buffering']['maxRequestBodyBytes'],
                         photo + overhead)

    def test_service_constant_reads_only_integer_literals(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'm.py'
            path.write_text('A = 10 * 1024 * 1024\nB = int("5")\n')
            self.assertEqual(manifests.service_constant(path, 'A'), 10485760)
            with self.assertRaises(ValueError):
                manifests.service_constant(path, 'B')
            with self.assertRaises(ValueError):
                manifests.service_constant(path, 'C')

    def test_probe_limits_match_the_manifests(self):
        self.assertEqual(manifests.LIMITS, {'api-body-limit': probe.API_LIMIT, 'photo-body-limit': probe.PHOTO_LIMIT})
        self.assertEqual(manifests.CHECK_TRANSPORT['responseHeaderTimeout'], f'{probe.RESPONSE_TIMEOUT:g}s')

    def test_traefik_image_is_pinned_and_matches_the_k3s_bundle(self):
        self.assertRegex(orchestrator.image('traefik'), r'^traefik:v3\.7\.15@sha256:[0-9a-f]{64}$')
        self.assertIn('Traefik v3.7.15', (GATEWAY / 'traefik-config.yaml').read_text())

    def test_manifests_name_no_image_and_no_latest(self):
        for name in ('ingress.yaml', 'middlewares.yaml', 'traefik-config.yaml', 'ingressroutes.yaml'):
            text = (GATEWAY / name).read_text()
            self.assertNotIn('"image"', text)
            self.assertNotIn(':latest', text)


def mutated(docs, kind, name, change):
    docs = deepcopy(docs)
    change(find(docs, kind, name))
    return docs


class Mutations(unittest.TestCase):
    """Each change must be rejected. The first six are the ones R1 found surviving in review."""

    def assertRejected(self, found, needle):
        self.assertTrue(found, 'mutation was not rejected')
        self.assertTrue(any(needle in p for p in found), found)

    def test_teacher_web_route_widened_or_redirected(self):
        def change(rule):
            def apply(d):
                d['spec']['routes'][0]['match'] = rule
            return mutated(ROUTES, 'IngressRoute', 'cirrus-teacher-web', apply)
        for rule in ("PathPrefix(`/`)", "Method(`GET`) && PathPrefix(`/`)",
                     "(Method(`GET`) || Method(`HEAD`) || Method(`POST`)) && Path(`/`)"):
            self.assertRejected(k8s_problems(routes=change(rule)), 'match')
        def other_service(d):
            d['spec']['routes'][0]['services'][0]['name'] = 'cirrus-auth'
        self.assertRejected(k8s_problems(routes=mutated(ROUTES, 'IngressRoute', 'cirrus-teacher-web', other_service)),
                            'services')
        dynamic = deepcopy(DYNAMIC)
        del dynamic['http']['routers']['teacher-web']
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'teacher-web')
        without = [d for d in ROUTES if d['metadata']['name'] != 'cirrus-teacher-web']
        self.assertRejected(k8s_problems(routes=without), 'IngressRoute objects')

    def test_tls_disabled(self):
        def change(d):
            d['metadata']['annotations']['traefik.ingress.kubernetes.io/router.tls'] = 'false'
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', change)), 'router.tls')
        def drop(d):
            del d['metadata']['annotations']['traefik.ingress.kubernetes.io/router.tls']
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api-attendance', drop)), 'missing')

    def test_wrong_ingress_class(self):
        def change(d):
            d['spec']['ingressClassName'] = 'nginx'
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', change)), 'ingressClassName')

    def test_more_buffer_memory(self):
        def change(d):
            d['spec']['buffering']['memRequestBodyBytes'] = 8 * 1048576
        found = k8s_problems(middlewares=mutated(MIDDLEWARES, 'Middleware', 'photo-body-limit', change))
        self.assertRejected(found, 'memRequestBodyBytes')

    def test_retry_reintroduced_or_its_interval_changed(self):
        docs = deepcopy(MIDDLEWARES) + [{'apiVersion': 'traefik.io/v1alpha1', 'kind': 'Middleware',
                                         'metadata': {'name': 'retry', 'namespace': 'cirrus'},
                                         'spec': {'retry': {'attempts': 2, 'initialInterval': '200ms'}}}]
        self.assertRejected(k8s_problems(middlewares=docs), 'replay public writes')
        def change(d):
            d['metadata']['annotations']['traefik.ingress.kubernetes.io/router.middlewares'] += ',cirrus-retry@kubernetescrd'
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', change)), 'replay public writes')
        dynamic = deepcopy(DYNAMIC)
        dynamic['http']['middlewares']['retry'] = {'retry': {'attempts': 2}}
        dynamic['http']['routers']['auth']['middlewares'].append('retry')
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'retry')

    def test_dial_timeout_changed(self):
        def change(d):
            d['spec']['forwardingTimeouts']['dialTimeout'] = '30s'
        found = k8s_problems(middlewares=mutated(MIDDLEWARES, 'ServersTransport', 'api-transport', change))
        self.assertRejected(found, 'dialTimeout')

    def test_strict_prefix_matching_removed(self):
        helm = deepcopy(HELM)
        values = json.loads(helm[0]['spec']['valuesContent'])
        values['additionalArguments'].pop(0)
        helm[0]['spec']['valuesContent'] = json.dumps(values)
        self.assertRejected(k8s_problems(helm=helm), 'additionalArguments')

    def test_commented_out_line_fails_closed(self):
        lines = (GATEWAY / 'traefik-config.yaml').read_text().splitlines()
        index = next(i for i, line in enumerate(lines) if '--providers.kubernetesingress.strictprefixmatching' in line)
        self.assertIn('valuesContent', lines[index])  # The arguments live on this one JSON line.
        # A "#" at column 0 drops the line: the arguments go with it, and that is a problem.
        dropped = '\n'.join(lines[:index] + ['#' + lines[index]] + lines[index + 1:])
        self.assertRejected(manifests.helm_problems(manifests.documents(dropped)), 'valuesContent')
        # An indented "#" is a YAML comment but not JSON: parsing refuses it.
        indented = '\n'.join(lines[:index] + ['    # ' + lines[index].strip()] + lines[index + 1:])
        with self.assertRaises(manifests.ParseError):
            manifests.documents(indented)

    def test_other_changes(self):
        def path(d):
            d['spec']['rules'][0]['http']['paths'][0]['pathType'] = 'ImplementationSpecific'
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', path)), 'pathType')
        def limit(d):
            d['metadata']['annotations']['traefik.ingress.kubernetes.io/router.middlewares'] = \
                'cirrus-photo-body-limit@kubernetescrd'
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', limit)), 'middlewares')
        def entry(d):
            d['metadata']['annotations']['traefik.ingress.kubernetes.io/router.entrypoints'] = 'web,websecure'
        self.assertRejected(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', entry)), 'entrypoints')
        def recognition(d):
            d['spec']['rules'][0]['http']['paths'].append(
                {'path': '/api/v1/recognition', 'pathType': 'Prefix',
                 'backend': {'service': {'name': 'cirrus-recognition', 'port': {'name': 'http'}}}})
        self.assertTrue(k8s_problems(ingress=mutated(INGRESS, 'Ingress', 'cirrus-api', recognition)))
        dynamic = deepcopy(DYNAMIC)
        dynamic['http']['services']['sample']['loadBalancer']['healthCheck']['interval'] = '10s'
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'interval')
        dynamic = deepcopy(DYNAMIC)
        dynamic['http']['routers']['auth']['rule'] = 'PathPrefix(`/api/v1/auth`)'
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'rule')

    def test_method_routes_widened_or_redirected(self):
        def recognition(rule):
            def change(d):
                d['spec']['routes'][0]['match'] = rule
            return mutated(ROUTES, 'IngressRoute', 'cirrus-api-recognition', change)
        # POST let through, the method dropped, the whole prefix opened, deeper paths let through.
        for rule in ("(Method(`GET`) || Method(`POST`)) && PathPrefix(`/api/v1/recognition/`)",
                     "Method(`GET`) && (Path(`/api/v1/recognition/jobs`) || PathPrefix(`/api/v1/recognition/jobs/`) "
                     "|| PathPrefix(`/api/v1/recognition/results/`))",
                     "Path(`/api/v1/recognition/jobs`) || PathPrefix(`/api/v1/recognition/jobs/`) "
                     "|| PathPrefix(`/api/v1/recognition/results/`)",
                     "Method(`GET`) && PathPrefix(`/api/v1/recognition`)"):
            self.assertRejected(k8s_problems(routes=recognition(rule)), 'match')
        def identity(change):
            return k8s_problems(routes=mutated(ROUTES, 'IngressRoute', 'cirrus-identity', change))
        def all_keystone(d):
            d['spec']['routes'][0]['match'] = "PathPrefix(`/identity/v3/`)"
        self.assertRejected(identity(all_keystone), 'match')
        def with_get(d):
            d['spec']['routes'][0]['match'] = \
                "(Method(`POST`) || Method(`DELETE`) || Method(`GET`)) && Path(`/identity/v3/auth/tokens`)"
        self.assertRejected(identity(with_get), 'match')
        def plain_http(d):
            d['spec']['routes'][0]['services'][0]['scheme'] = 'http'
        self.assertRejected(identity(plain_http), 'scheme')
        def no_tls(d):
            del d['spec']['tls']
        self.assertRejected(identity(no_tls), 'tls')
        def strip_header(d):
            d['spec']['routes'][0]['middlewares'].append({'name': 'strip-subject-token'})
        self.assertRejected(identity(strip_header), 'middlewares')
        def web_entry(d):
            d['spec']['entryPoints'] = ['web', 'websecure']
        self.assertRejected(k8s_problems(routes=mutated(ROUTES, 'IngressRoute', 'cirrus-api-recognition', web_entry)),
                            'entryPoints')
        extra = deepcopy(ROUTES) + [dict(deepcopy(ROUTES[1]), metadata={'name': 'keystone-all', 'namespace': 'cirrus'})]
        self.assertRejected(k8s_problems(routes=extra), 'IngressRoute objects')
        self.assertRejected(k8s_problems(routes=[]), 'IngressRoute objects')

    def test_keystone_tls_weakened(self):
        def skip(d):
            d['spec']['insecureSkipVerify'] = True
        self.assertRejected(k8s_problems(middlewares=mutated(MIDDLEWARES, 'ServersTransport', 'keystone-transport', skip)),
                            'insecureSkipVerify')
        def no_ca(d):
            del d['spec']['rootCAs']
        self.assertRejected(k8s_problems(middlewares=mutated(MIDDLEWARES, 'ServersTransport', 'keystone-transport', no_ca)),
                            'rootCAs')
        helm = deepcopy(HELM)
        values = json.loads(helm[0]['spec']['valuesContent'])
        values['additionalArguments'].remove('--providers.kubernetescrd.allowExternalNameServices=true')
        helm[0]['spec']['valuesContent'] = json.dumps(values)
        self.assertRejected(k8s_problems(helm=helm), 'additionalArguments')

    def test_photo_limit_back_at_10_mib(self):
        def change(d):
            d['spec']['buffering']['maxRequestBodyBytes'] = 10 * 1048576
        self.assertRejected(k8s_problems(middlewares=mutated(MIDDLEWARES, 'Middleware', 'photo-body-limit', change)),
                            'maxRequestBodyBytes')
        dynamic = deepcopy(DYNAMIC)
        dynamic['http']['middlewares']['photo-body-limit']['buffering']['maxRequestBodyBytes'] = 10 * 1048576
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'maxRequestBodyBytes')

    def test_check_config_method_routes_follow_the_ingressroutes(self):
        dynamic = deepcopy(DYNAMIC)
        dynamic['http']['routers']['identity']['rule'] = "Path(`/identity/v3/auth/tokens`)"
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'identity')
        dynamic = deepcopy(DYNAMIC)
        del dynamic['http']['routers']['recognition']
        self.assertRejected(manifests.check_config_problems(dynamic, STATIC, PREFIXES), 'recognition')

    def test_not_json_flow_yaml_fails_closed(self):
        with self.assertRaises(manifests.ParseError):
            manifests.documents('kind: Ingress\nmetadata:\n  name: x\n')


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

    def test_failure_budget_follows_the_load(self):
        # Half the requests go to the stopped backend until the health check (1 s + 0.5 s,
        # plus margin) removes it: about rate / 2 * 2.5 s, plus 5.
        self.assertEqual(probe.failure_budget(self.load(step=0.05)), 30)   # 20 requests/s
        self.assertEqual(probe.failure_budget(self.load(step=0.1)), 18)    # 10 requests/s
        self.assertEqual(probe.failure_budget([(0.0, 'a')]), 5)
        # The hosted run that failed a fixed cap of 20: 410 requests in 18 s, 21 failures.
        fast = [(i * 18 / 409, 'ab'[i % 2] if i < 70 else ('a' if i >= 91 else None)) for i in range(410)]
        summary, problems = probe.judge_failover(fast)
        self.assertEqual(problems, [])
        self.assertEqual((summary['failures'], summary['max_failures']), (21, 34))

    def test_detection_time_covers_the_health_check(self):
        health = manifests.CHECK_HEALTH
        seconds = float(health['interval'].rstrip('s')) + float(health['timeout'].removesuffix('ms')) / 1000
        self.assertGreaterEqual(probe.DETECTION_S, seconds + 1)

    def test_failover_without_failures_passes(self):
        self.assertEqual(probe.judge_failover(self.load())[1], [])

    def test_failover_window_failure_count_tail_and_precondition(self):
        long_gap = [None] + ['a'] * 120 + [None]
        self.assertTrue(any('continued' in p for p in probe.judge_failover(self.load(gap=long_gap))[1]))
        self.assertTrue(any('31 failed requests, at most 30' in p
                            for p in probe.judge_failover(self.load(gap=[None] * 31))[1]))
        self.assertTrue(any('at most 20' in p for p in probe.judge_failover(self.load(gap=[None] * 21), max_failures=20)[1]))
        self.assertTrue(any('only 10 requests' in p for p in probe.judge_failover(self.load(after=10))[1]))
        late_b = self.load() + [(99.0, 'b')] + [(100 + i, 'a') for i in range(120)]
        self.assertEqual(probe.judge_failover(late_b)[1], [])  # The stop is located from traffic.
        never = [(i * 0.05, 'a') for i in range(300)]
        self.assertIn('never answered', probe.judge_failover(never)[1][0])
        early = [(0.0, None)] + self.load()[1:]
        self.assertTrue(any('both backends were up' in p for p in probe.judge_failover(early)[1]))

    def test_rejoin(self):
        latency, problems = probe.judge_rejoin(10.0, 11.2, 3, 0, 30)
        self.assertEqual(problems, [])
        self.assertAlmostEqual(latency, 1.2)
        self.assertIn('no traffic', probe.judge_rejoin(10.0, None, 3, 0, 30)[1][0])
        self.assertIn('rejoined 4.50 s after it was up', probe.judge_rejoin(10.0, 14.5, 3, 0, 30)[1][0])
        self.assertIn('1 requests failed', probe.judge_rejoin(10.0, 11.2, 3, 1, 30)[1][0])
        self.assertIn('never left the pool', probe.judge_rejoin(10.0, 10.1, 3, 0, 0)[1][0])

    def test_rejoin_without_a_health_measurement_is_not_a_zero_latency_pass(self):
        latency, problems = probe.judge_rejoin(None, 11.0, 3, 0, 30)
        self.assertIsNone(latency)
        self.assertIn('rejoin timing unavailable', problems[0])
        self.assertIn('rejoin timing unavailable', probe.judge_rejoin(12.0, 11.0, 3, 0, 30)[1][0])

    def test_rejoin_phase_with_health_never_seen_fails(self):
        """R1's reproduction: b answers through the gateway, its direct health check never does."""
        answers = iter([(200, {'instance': 'a'}, '', 0.0)] * 3 + [(200, {'instance': 'b'}, '', 0.0)])
        gateway = mock.Mock()
        gateway.request.side_effect = lambda *a, **k: next(answers)
        args = mock.Mock(wait=5.0, within=3.0, requests=10)
        with mock.patch.object(probe, 'backend_up', return_value=False), mock.patch.object(probe.time, 'sleep'), \
                mock.patch('sys.stderr'):
            summary, problems = probe.phase_rejoin(gateway, args)
        self.assertIsNone(summary['rejoin_after_up_s'])
        self.assertTrue(any('timing unavailable' in p for p in problems), problems)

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
        cases = {case: (method, path, size, expect, *rest) for case, method, path, size, expect, *rest
                 in probe.routing_cases()}
        self.assertEqual(len(cases), len(probe.routing_cases()), 'case names must be unique')
        unrouted = {path for method, path, _, expect, *_ in cases.values() if expect['status'] == 404 and method == 'GET'}
        self.assertEqual(unrouted, set(probe.UNROUTED))
        refused_methods = {(method, path) for method, path, _, expect, *_ in cases.values()
                           if expect['status'] == 404 and method != 'GET'}
        self.assertEqual(refused_methods, set(probe.WRONG_METHOD))
        refused = [size for _, _, size, expect, *_ in cases.values() if expect['status'] == 413]
        self.assertEqual(sorted(refused), [-(probe.PHOTO_LIMIT + 1), -(probe.API_LIMIT + 1), -(probe.API_LIMIT + 1)])
        accepted = [size for _, _, size, expect, *_ in cases.values() if expect.get('body_bytes')]
        self.assertIn(probe.PHOTO_LIMIT, accepted)
        self.assertIn(10 * 1048576, accepted)
        self.assertIn(probe.API_LIMIT, accepted)
        self.assertTrue(any(expect['status'] == 504 for _, _, _, expect, *_ in cases.values()))
        revoke = cases['DELETE token (revoke)']
        self.assertEqual(revoke[3]['keystone_headers'], revoke[4])  # what is sent must arrive

    def test_routing_judges_keystone_headers_both_ways(self):
        expect = {'status': 200, 'route': 'identity', 'keystone_headers': probe.keystone_headers('c', 's'),
                  'reply_headers': {'X-Subject-Token': 'issued-by-a'}}
        good = {'instance': 'a', 'route': 'identity', 'keystone_headers': probe.keystone_headers('c', 's')}
        ok = dict(self.result(expect, 200, good), reply_headers={'x-subject-token': 'issued-by-a'})
        self.assertEqual(probe.judge_routing([ok]), [])
        stripped = dict(ok, data=dict(good, keystone_headers=probe.keystone_headers('c', None)))
        self.assertIn('keystone_headers', probe.judge_routing([stripped])[0])
        no_reply = dict(ok, reply_headers={})
        self.assertIn('response header X-Subject-Token', probe.judge_routing([no_reply])[0])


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

    def test_keystone_headers_echoed_and_token_issued(self):
        request = urllib.request.Request(self.base + '/identity/v3/auth/tokens', data=b'{}', method='POST')
        with urllib.request.urlopen(request, timeout=5) as response:
            body = json.loads(response.read())
            self.assertEqual(response.headers['X-Subject-Token'], 'issued-by-a')
        self.assertEqual(body['keystone_headers'], {'X-Auth-Token': None, 'X-Subject-Token': None})
        request = urllib.request.Request(self.base + '/identity/v3/auth/tokens', method='DELETE',
                                         headers={'X-Auth-Token': 'c', 'X-Subject-Token': 's'})
        with urllib.request.urlopen(request, timeout=5) as response:
            body = json.loads(response.read())
            self.assertIsNone(response.headers['X-Subject-Token'])
        self.assertEqual(body['keystone_headers'], {'X-Auth-Token': 'c', 'X-Subject-Token': 's'})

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
