"""S03-18 gateway configuration check: the Kubernetes objects and the check config, exactly.

    python3 -B scripts/gateway/manifests.py      (part of make validate)

The manifests in infrastructure/kubernetes/gateway/ are JSON-flow YAML: each document is a
JSON object, separated by `---` lines, with comments only on lines that start with `#`. They
are parsed, not pattern-matched, and every setting the gateway depends on is compared with
SPEC below: TLS, ingress class, entry point, routes, body limits, buffer memory, upstream
timeouts, the HelmChartConfig arguments (strict prefix matching, client timeouts, ExternalName
services). Unknown or missing keys are problems too, so a setting cannot be added or dropped
unnoticed. No retry middleware may exist: the gateway must not replay public writes.

Three routes need a method as well as a path, which a Kubernetes Ingress cannot express, so
they are Traefik IngressRoutes (ingressroutes.yaml): the Recognition read API (GET only; its
POST /jobs is service-only), the Keystone token API (POST to sign in, DELETE to revoke,
nothing else under /identity/v3) and the teacher UI (S03-24: GET and HEAD on /, /index.html
and /assets/<file>, the files of its image; scripts/checks/web_image.py checks the same layout).
The photo limit is read from the attendance service, so the gateway and the upload
validation cannot drift apart.

check/dynamic.toml (the Traefik file-provider copy used by make gateway-check) must route
and limit the same way; its documented differences are pinned here as well.

S03-17: tlsstore.yaml is the default TLSStore, whose defaultCertificate names the deployer's
kubernetes.io/tls Secret cirrus-gateway-tls by name only, so no route falls back to Traefik's
self-signed default. A missing store, a store with another name or no Secret, a Secret object
or PEM data anywhere in the gateway directory, and insecureSkipVerify in any gateway object
or check config are problems. check-tls/ (make gateway-tls-check) is pinned too: websecure on
:443 is its only entry point, so nothing listens on :80.
Exit 0 = PASS, 1 = problems. Standard library only.
"""
import ast
import json
from pathlib import Path
import sys
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'checks'))
import web_image  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
GATEWAY = ROOT / 'infrastructure/kubernetes/gateway'
CONTRACTS = ROOT / 'contracts/http/v1'
NAMESPACE = 'cirrus'
ATTENDANCE = ROOT / 'services/attendance'
PUBLIC = ('auth', 'students', 'attendance', 'notifications')  # Ingress routes; recognition: below
MiB = 1024 * 1024


def service_constant(path, name):
    """An integer constant (a literal or a product of literals) from a service module."""
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name):
            value = node.value
            factors = []
            while isinstance(value, ast.BinOp) and isinstance(value.op, ast.Mult):
                factors.append(value.right)
                value = value.left
            factors.append(value)
            if all(isinstance(f, ast.Constant) and type(f.value) is int for f in factors):
                product = 1
                for f in factors:
                    product *= f.value
                return product
            raise ValueError(f'{path.name}: {name} is not an integer literal product')
    raise ValueError(f'{path.name}: {name} not found')


# The upload endpoint accepts a photo of MAX_PHOTO_BYTES inside a multipart body of at most
# MAX_PHOTO_BYTES + MAX_MULTIPART_OVERHEAD (services/attendance/http.py). The gateway must let
# exactly that body through, or a full-size photo gets 413 before the service sees it.
PHOTO_BODY = (service_constant(ATTENDANCE / 'http.py', 'MAX_PHOTO_BYTES')
              + service_constant(ATTENDANCE / 'photos.py', 'MAX_MULTIPART_OVERHEAD'))
LIMITS = {'api-body-limit': 1 * MiB, 'photo-body-limit': PHOTO_BODY}
LIMIT_FOR = {'attendance': 'photo-body-limit'}  # every other route: api-body-limit
BUFFER_MEMORY = 1 * MiB
TRANSPORT = {'dialTimeout': '5s', 'responseHeaderTimeout': '30s', 'idleConnTimeout': '90s'}
CLIENT_TIMEOUTS = {'readTimeout': '120s', 'idleTimeout': '180s'}
HELM_ARGUMENTS = ['--providers.kubernetesingress.strictprefixmatching=true',
                  '--providers.kubernetescrd.allowExternalNameServices=true'] + [
    f'--entryPoints.{entry}.transport.respondingTimeouts.{key}={value}'
    for entry in ('websecure', 'web') for key, value in CLIENT_TIMEOUTS.items()]
# S03-17: the web entry point is not published by the Service (no :80 on the node). The map form
# is the one the chart k3s v1.35.10+k3s1 embeds (traefik 40.1.7+up40.1.0) reads.
HELM_VALUES = {'additionalArguments': HELM_ARGUMENTS, 'ports': {'web': {'expose': {'default': False}}}}
INGRESSES = {'cirrus-api': ('auth', 'students', 'notifications'), 'cirrus-api-attendance': ('attendance',)}
# Keystone stays outside Kubernetes (DevStack). The browser reaches only its token API, through
# the gateway, so sign-in and revocation are same-origin. Traefik forwards X-Auth-Token and
# X-Subject-Token both ways unchanged; no middleware here touches headers.
IDENTITY_PATH = '/identity/v3/auth/tokens'
IDENTITY_METHODS = ('POST', 'DELETE')
KEYSTONE_SERVICE, KEYSTONE_PORT, KEYSTONE_CA = 'cirrus-keystone', 443, 'cirrus-keystone-ca'
RECOGNITION_SERVICE = 'cirrus-recognition-api'
# The teacher UI: static files only (infrastructure/docker/teacher-web). Anything that is not one
# of its files, including /mockServiceWorker.js, gets the gateway's 404 and never reaches it.
WEB_SERVICE = 'cirrus-teacher-web'
WEB_METHODS = ('GET', 'HEAD')


COMMON = ROOT / 'contracts/common/v1.json'
# The contract writes "end of string" as a lookahead, which Go's regexp (RE2) lacks.
ID_END = '(?![\\s\\S])'


def id_segment():
    """The contract's Id pattern as an RE2 fragment without anchors. Fails closed on any
    other shape, so a changed Id definition must be looked at, not silently translated."""
    pattern = json.loads(COMMON.read_text(encoding='utf-8'))['$defs']['Id']['pattern']
    body = pattern[1:-len(ID_END)] if pattern.startswith('^') and pattern.endswith(ID_END) else None
    if not body or any(c in body for c in '/()|^$.?*+\\'):
        raise ValueError(f'contracts/common/v1.json: Id pattern {pattern!r} has an unexpected shape')
    return body


def recognition_rule(prefix):
    """GET only: the list and the two read endpoints of the Recognition contract, each with
    exactly one ID segment (deeper paths such as /jobs/a/b match nothing)."""
    return (f'Method(`GET`) && (Path(`{prefix}/jobs`) '
            f'|| PathRegexp(`^{prefix}/(jobs|results)/{id_segment()}$`))')


def identity_rule():
    methods = ' || '.join(f'Method(`{m}`)' for m in IDENTITY_METHODS)
    return f'({methods}) && Path(`{IDENTITY_PATH}`)'


def web_rule():
    """GET and HEAD on the teacher UI's files only: the page and one level of hashed assets.
    The asset pattern is the image's own (web_image.ASSET), so every file it serves is routed."""
    methods = ' || '.join(f'Method(`{m}`)' for m in WEB_METHODS)
    return (f'({methods}) && (Path(`/`) || Path(`/index.html`) '
            f'|| PathRegexp(`^/{web_image.ASSET.pattern}$`))')


def route_rules(prefixes):
    return {'recognition': recognition_rule(prefixes['recognition']), 'identity': identity_rule(),
            'teacher-web': web_rule()}


def expected_routes(prefixes):
    rules = route_rules(prefixes)
    def route(name, rule, service):
        return {'apiVersion': 'traefik.io/v1alpha1', 'kind': 'IngressRoute',
                'metadata': {'name': name, 'namespace': NAMESPACE},
                'spec': {'entryPoints': ['websecure'], 'tls': {}, 'routes': [
                    {'kind': 'Rule', 'match': rule, 'middlewares': [{'name': 'api-body-limit'}],
                     'services': [service]}]}}
    return [
        route('cirrus-api-recognition', rules['recognition'],
              {'name': RECOGNITION_SERVICE, 'port': 'http', 'serversTransport': 'api-transport'}),
        route('cirrus-identity', rules['identity'],
              {'name': KEYSTONE_SERVICE, 'port': KEYSTONE_PORT, 'scheme': 'https',
               'passHostHeader': False, 'serversTransport': 'keystone-transport'}),
        route('cirrus-teacher-web', rules['teacher-web'],
              {'name': WEB_SERVICE, 'port': 'http', 'serversTransport': 'api-transport'}),
    ]
# S03-17: the certificate on websecure. Traefik uses only the TLSStore named "default"; the
# Secret is created by the deployer (README, "Gateway certificate"), never committed.
TLS_STORE, GATEWAY_SECRET = 'default', 'cirrus-gateway-tls'
CHECK_TLS_STATIC = {'global': {'checkNewVersion': False, 'sendAnonymousUsage': False}, 'log': {'level': 'ERROR'},
                    'entryPoints': {'websecure': {'address': ':443'}},
                    'providers': {'file': {'directory': '/config/dynamic', 'watch': False}}}
CHECK_TLS_ROUTES = {'http': {
    'routers': {'all': {'entryPoints': ['websecure'], 'rule': 'PathPrefix(`/`)', 'service': 'backend', 'tls': {}}},
    'services': {'backend': {'loadBalancer': {'servers': [{'url': 'http://backend:8080'}]}}}}}
CHECK_TLS_STORE = {'tls': {'stores': {'default': {'defaultCertificate': {
    'certFile': '/config/certs/tls.crt', 'keyFile': '/config/certs/tls.key'}}}}}


def expected_tlsstore():
    return {'apiVersion': 'traefik.io/v1alpha1', 'kind': 'TLSStore',
            'metadata': {'name': TLS_STORE, 'namespace': NAMESPACE},
            'spec': {'defaultCertificate': {'secretName': GATEWAY_SECRET}}}


def tlsstore_problems(docs):
    """The default TLSStore, exactly. The first problems say what a client would then get."""
    stores = [d for d in docs if d.get('kind') == 'TLSStore']
    if not stores:
        return ['tlsstore.yaml: no TLSStore; Traefik would serve its self-signed default certificate on websecure']
    problems = []
    if len(docs) != 1 or len(stores) != 1:
        problems.append(f'tlsstore.yaml: {len(docs)} objects, expected exactly one TLSStore')
    store = stores[0]
    if store.get('metadata', {}).get('name') != TLS_STORE:
        problems.append(f'tlsstore.yaml: TLSStore {store.get("metadata", {}).get("name")!r} is ignored by Traefik, '
                        f'which uses only the one named {TLS_STORE!r}')
    cert_ref = store.get('spec', {}).get('defaultCertificate', {}).get('secretName') \
        if isinstance(store.get('spec', {}).get('defaultCertificate'), dict) else None
    if cert_ref != GATEWAY_SECRET:
        problems.append(f'tlsstore.yaml: defaultCertificate.secretName is {cert_ref!r}, expected {GATEWAY_SECRET!r} '
                        '(without it Traefik serves its self-signed default)')
    return problems + diff('tlsstore.yaml', store, expected_tlsstore())


def insecure_problems(named):
    """insecureSkipVerify in any gateway object or check config, whatever its value."""
    return [f'{where}: insecureSkipVerify is set; every TLS connection of the gateway must verify its peer'
            for where, value in named.items() if 'insecureskipverify' in json.dumps(value).lower()]


def committed_secret_problems(named):
    """The certificate and its key come from the deployer; no Secret or PEM data in git."""
    problems = [f'{where}: a Secret object; the gateway Secret is created by the deployer, never committed'
                for where, docs in named.items() if isinstance(docs, list)
                and any(d.get('kind') == 'Secret' for d in docs)]
    for path in sorted(GATEWAY.rglob('*')):
        if path.is_file() and b'-----BEGIN' in path.read_bytes():
            problems.append(f'{path.relative_to(GATEWAY)}: PEM data; certificates and keys are never committed')
    return problems


def check_tls_problems(static, routes, store):
    """check-tls/: websecure on :443 only (nothing on :80), the TLS route, the default store."""
    return (diff('check-tls/traefik.toml', static, CHECK_TLS_STATIC)
            + diff('check-tls/routes.toml', routes, CHECK_TLS_ROUTES)
            + diff('check-tls/store.toml', store, CHECK_TLS_STORE))


# The check's deliberate differences (README, "make gateway-check").
CHECK_TRANSPORT = {'dialTimeout': '1s', 'responseHeaderTimeout': '5s', 'idleConnTimeout': '90s'}
CHECK_HEALTH = {'path': '/healthz', 'interval': '1s', 'timeout': '500ms'}
CHECK_SERVERS = ['http://backend-a:8080', 'http://backend-b:8080']


class ParseError(ValueError):
    pass


def documents(text):
    """JSON objects of a JSON-flow YAML stream. Fails closed on anything else."""
    docs, chunk = [], []
    for line in text.splitlines() + ['---']:
        if line.rstrip() == '---':
            body = '\n'.join(chunk).strip()
            chunk = []
            if not body:
                continue
            try:
                value = json.loads(body)
            except ValueError as error:
                raise ParseError(f'document {len(docs) + 1} is not JSON-flow YAML: {error}') from None
            if not isinstance(value, dict):
                raise ParseError(f'document {len(docs) + 1} is not an object')
            docs.append(value)
        elif not line.startswith('#'):
            chunk.append(line)
    return docs


def load(name):
    return documents((GATEWAY / name).read_text(encoding='utf-8'))


def contract_prefixes():
    return {path.name.split('.')[0]: json.loads(path.read_text())['servers'][0]['url']
            for path in sorted(CONTRACTS.glob('*.openapi.json'))}


def expected_ingress(name, prefixes):
    limit = LIMIT_FOR.get(INGRESSES[name][0], 'api-body-limit')
    return {
        'apiVersion': 'networking.k8s.io/v1', 'kind': 'Ingress',
        'metadata': {'name': name, 'namespace': NAMESPACE, 'annotations': {
            'traefik.ingress.kubernetes.io/router.entrypoints': 'websecure',
            'traefik.ingress.kubernetes.io/router.tls': 'true',
            'traefik.ingress.kubernetes.io/router.middlewares': f'{NAMESPACE}-{limit}@kubernetescrd'}},
        'spec': {'ingressClassName': 'traefik', 'rules': [{'http': {'paths': [
            {'path': prefixes[service], 'pathType': 'Prefix',
             'backend': {'service': {'name': f'cirrus-{service}', 'port': {'name': 'http'}}}}
            for service in INGRESSES[name]]}}]},
    }


def expected_middlewares():
    out = [{'apiVersion': 'traefik.io/v1alpha1', 'kind': 'Middleware',
            'metadata': {'name': name, 'namespace': NAMESPACE},
            'spec': {'buffering': {'maxRequestBodyBytes': limit, 'memRequestBodyBytes': BUFFER_MEMORY}}}
           for name, limit in LIMITS.items()]
    out.append({'apiVersion': 'traefik.io/v1alpha1', 'kind': 'ServersTransport',
                'metadata': {'name': 'api-transport', 'namespace': NAMESPACE},
                'spec': {'forwardingTimeouts': dict(TRANSPORT)}})
    # TLS to Keystone, verified against the DevStack CA only (never insecureSkipVerify).
    out.append({'apiVersion': 'traefik.io/v1alpha1', 'kind': 'ServersTransport',
                'metadata': {'name': 'keystone-transport', 'namespace': NAMESPACE},
                'spec': {'rootCAs': [{'configMap': KEYSTONE_CA}], 'forwardingTimeouts': dict(TRANSPORT)}})
    return out


def diff(where, found, wanted, path=''):
    """Every difference between two JSON values, as readable problems."""
    if isinstance(found, dict) and isinstance(wanted, dict):
        problems = []
        for key in sorted(set(found) | set(wanted)):
            here = f'{path}.{key}' if path else key
            if key not in found:
                problems.append(f'{where}: {here} is missing (expected {json.dumps(wanted[key])})')
            elif key not in wanted:
                problems.append(f'{where}: {here} is not expected ({json.dumps(found[key])})')
            else:
                problems += diff(where, found[key], wanted[key], here)
        return problems
    if isinstance(found, list) and isinstance(wanted, list) and len(found) == len(wanted):
        return [p for i, (f, w) in enumerate(zip(found, wanted)) for p in diff(where, f, w, f'{path}[{i}]')]
    if found != wanted or type(found) is not type(wanted):
        return [f'{where}: {path or "value"} is {json.dumps(found)}, expected {json.dumps(wanted)}']
    return []


def by_name(docs, kind):
    return {d.get('metadata', {}).get('name'): d for d in docs if d.get('kind') == kind}


def retry_problems(where, docs):
    text = json.dumps(docs)
    return [f'{where}: a retry middleware is configured; the gateway must not replay public writes'] \
        if '"retry"' in text or 'retry@' in text or '-retry' in text else []


def kind_by_name(where, docs, kind, wanted):
    """Exactly the `wanted` documents of `kind`, compared key by key."""
    found = by_name(docs, kind)
    names = [d['metadata']['name'] for d in wanted]
    problems = []
    if len(docs) != len(found) or set(found) != set(names):
        problems.append(f'{where}: {kind} objects {sorted(map(str, found))}, expected {sorted(names)} and nothing else')
    for doc in wanted:
        name = doc['metadata']['name']
        if name in found:
            problems += diff(f'{where} {name}', found[name], doc)
    return problems


def kubernetes_problems(ingress, middlewares, helm, prefixes, routes):
    problems = []
    if set(prefixes) != set(PUBLIC) | {'recognition'}:
        problems.append(f'contracts: services {sorted(prefixes)}, expected {sorted(PUBLIC)} + recognition')
        return problems
    found = by_name(ingress, 'Ingress')
    if len(ingress) != len(found) or set(found) != set(INGRESSES):
        problems.append(f'ingress.yaml: Ingress objects {sorted(found)}, expected {sorted(INGRESSES)} and nothing else')
    for name in INGRESSES:
        if name in found:
            problems += diff(f'ingress.yaml {name}', found[name], expected_ingress(name, prefixes))
    wanted = {(d['kind'], d['metadata']['name']): d for d in expected_middlewares()}
    have = {(d.get('kind'), d.get('metadata', {}).get('name')): d for d in middlewares}
    for key in sorted(set(have) - set(wanted), key=str):
        problems.append(f'middlewares.yaml: {key[0]} {key[1]} is not expected')
    for key in sorted(wanted, key=str):
        if key not in have:
            problems.append(f'middlewares.yaml: {key[0]} {key[1]} is missing')
        else:
            problems += diff(f'middlewares.yaml {key[1]}', have[key], wanted[key])
    problems += kind_by_name('ingressroutes.yaml', routes, 'IngressRoute', expected_routes(prefixes))
    problems += retry_problems('middlewares.yaml', middlewares) + retry_problems('ingress.yaml', ingress)
    problems += retry_problems('ingressroutes.yaml', routes)
    problems += helm_problems(helm)
    return problems


def helm_problems(helm):
    if len(helm) != 1 or helm[0].get('kind') != 'HelmChartConfig':
        return ['traefik-config.yaml: expected exactly one HelmChartConfig']
    doc = helm[0]
    shell = {k: v for k, v in doc.items() if k != 'spec'}
    problems = diff('traefik-config.yaml', shell, {'apiVersion': 'helm.cattle.io/v1', 'kind': 'HelmChartConfig',
                                                   'metadata': {'name': 'traefik', 'namespace': 'kube-system'}})
    spec = doc.get('spec', {})
    if set(spec) != {'valuesContent'}:
        problems.append(f'traefik-config.yaml: spec keys {sorted(spec)}, expected only valuesContent')
    try:
        values = json.loads(spec.get('valuesContent', ''))
    except ValueError as error:
        return problems + [f'traefik-config.yaml: valuesContent is not JSON: {error}']
    web = (values.get('ports') or {}).get('web') if isinstance(values, dict) else None
    if not (isinstance(web, dict) and web.get('expose') == {'default': False}):
        problems.append('traefik-config.yaml: valuesContent must set ports.web.expose to {"default": false}; '
                        'otherwise the k3s Service publishes plain HTTP on :80 (S03-17)')
    return problems + diff('traefik-config.yaml valuesContent', values, HELM_VALUES)


def check_config_problems(dynamic, static, prefixes):
    problems, http = [], dynamic.get('http', {})
    routers, middlewares = http.get('routers', {}), http.get('middlewares', {})
    wanted_routers = {
        name: {'entryPoints': ['web'], 'service': 'sample',
               'rule': f'Path(`{prefixes[name]}`) || PathPrefix(`{prefixes[name]}/`)',
               'middlewares': [f'route-{name}', LIMIT_FOR.get(name, 'api-body-limit')]}
        for name in PUBLIC}
    # The method routes use the IngressRoute rules verbatim, so the check proves those rules.
    wanted_routers.update({
        name: {'entryPoints': ['web'], 'service': 'sample', 'rule': rule,
               'middlewares': [f'route-{name}', 'api-body-limit']}
        for name, rule in route_rules(prefixes).items()})
    problems += diff('check/dynamic.toml routers', routers, wanted_routers)
    wanted_mw = {name: {'buffering': {'maxRequestBodyBytes': limit, 'memRequestBodyBytes': BUFFER_MEMORY}}
                 for name, limit in LIMITS.items()}
    wanted_mw.update({f'route-{name}': {'headers': {'customRequestHeaders': {'X-Cirrus-Route': name}}}
                      for name in PUBLIC + tuple(route_rules(prefixes))})
    problems += diff('check/dynamic.toml middlewares', middlewares, wanted_mw)
    pool = http.get('services', {}).get('sample', {}).get('loadBalancer', {})
    problems += diff('check/dynamic.toml pool', pool, {
        'serversTransport': 'api-transport', 'servers': [{'url': url} for url in CHECK_SERVERS],
        'healthCheck': CHECK_HEALTH})
    transport = http.get('serversTransports', {}).get('api-transport', {}).get('forwardingTimeouts')
    problems += diff('check/dynamic.toml api-transport', transport, CHECK_TRANSPORT)
    web = static.get('entryPoints', {}).get('web', {})
    problems += diff('check/traefik.toml web', web.get('transport', {}).get('respondingTimeouts'), CLIENT_TIMEOUTS)
    return problems


def problems():
    try:
        ingress, middlewares, helm = load('ingress.yaml'), load('middlewares.yaml'), load('traefik-config.yaml')
        routes, tlsstore = load('ingressroutes.yaml'), load('tlsstore.yaml')
    except (OSError, ParseError) as error:
        return [str(error)]
    prefixes = contract_prefixes()
    found = kubernetes_problems(ingress, middlewares, helm, prefixes, routes)
    if found and found[0].startswith('contracts:'):
        return found
    def toml(name):
        return tomllib.loads((GATEWAY / name).read_text(encoding='utf-8'))
    dynamic, static = toml('check/dynamic.toml'), toml('check/traefik.toml')
    tls_check = {name: toml(f'check-tls/{name}') for name in ('traefik.toml', 'routes.toml', 'store.toml')}
    named = {'ingress.yaml': ingress, 'middlewares.yaml': middlewares, 'traefik-config.yaml': helm,
             'ingressroutes.yaml': routes, 'tlsstore.yaml': tlsstore, 'check/dynamic.toml': dynamic,
             'check/traefik.toml': static, **{f'check-tls/{n}': v for n, v in tls_check.items()}}
    return (found + check_config_problems(dynamic, static, prefixes) + tlsstore_problems(tlsstore)
            + insecure_problems(named) + committed_secret_problems(named)
            + check_tls_problems(tls_check['traefik.toml'], tls_check['routes.toml'], tls_check['store.toml']))


def main():
    found = problems()
    for problem in found:
        print(f'FAIL: {problem}')
    if not found:
        print('PASS: gateway manifests and check configs (S03-18, S03-17 certificate)')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
