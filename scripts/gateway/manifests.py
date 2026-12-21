"""S03-18 gateway configuration check: the Kubernetes objects and the check config, exactly.

    python3 -B scripts/gateway/manifests.py      (part of make validate)

The manifests in infrastructure/kubernetes/gateway/ are JSON-flow YAML: each document is a
JSON object, separated by `---` lines, with comments only on lines that start with `#`. They
are parsed, not pattern-matched, and every setting the gateway depends on is compared with
SPEC below: TLS, ingress class, entry point, routes, body limits, buffer memory, upstream
timeouts, the HelmChartConfig arguments (strict prefix matching, client timeouts). Unknown
or missing keys are problems too, so a setting cannot be added or dropped unnoticed. No
retry middleware may exist: the gateway must not replay public writes.

check/dynamic.toml (the Traefik file-provider copy used by make gateway-check) must route
and limit the same way; its documented differences are pinned here as well.
Exit 0 = PASS, 1 = problems. Standard library only.
"""
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
GATEWAY = ROOT / 'infrastructure/kubernetes/gateway'
CONTRACTS = ROOT / 'contracts/http/v1'
NAMESPACE = 'cirrus'
PUBLIC = ('auth', 'students', 'attendance', 'notifications')  # recognition is service-only
MiB = 1024 * 1024
LIMITS = {'api-body-limit': 1 * MiB, 'photo-body-limit': 10 * MiB}
LIMIT_FOR = {'attendance': 'photo-body-limit'}  # every other route: api-body-limit
BUFFER_MEMORY = 1 * MiB
TRANSPORT = {'dialTimeout': '5s', 'responseHeaderTimeout': '30s', 'idleConnTimeout': '90s'}
CLIENT_TIMEOUTS = {'readTimeout': '120s', 'idleTimeout': '180s'}
HELM_ARGUMENTS = ['--providers.kubernetesingress.strictprefixmatching=true'] + [
    f'--entryPoints.{entry}.transport.respondingTimeouts.{key}={value}'
    for entry in ('websecure', 'web') for key, value in CLIENT_TIMEOUTS.items()]
INGRESSES = {'cirrus-api': ('auth', 'students', 'notifications'), 'cirrus-api-attendance': ('attendance',)}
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


def kubernetes_problems(ingress, middlewares, helm, prefixes):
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
    problems += retry_problems('middlewares.yaml', middlewares) + retry_problems('ingress.yaml', ingress)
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
    return problems + diff('traefik-config.yaml valuesContent', values, {'additionalArguments': HELM_ARGUMENTS})


def check_config_problems(dynamic, static, prefixes):
    problems, http = [], dynamic.get('http', {})
    routers, middlewares = http.get('routers', {}), http.get('middlewares', {})
    wanted_routers = {
        name: {'entryPoints': ['web'], 'service': 'sample',
               'rule': f'Path(`{prefixes[name]}`) || PathPrefix(`{prefixes[name]}/`)',
               'middlewares': [f'route-{name}', LIMIT_FOR.get(name, 'api-body-limit')]}
        for name in PUBLIC}
    problems += diff('check/dynamic.toml routers', routers, wanted_routers)
    wanted_mw = {name: {'buffering': {'maxRequestBodyBytes': limit, 'memRequestBodyBytes': BUFFER_MEMORY}}
                 for name, limit in LIMITS.items()}
    wanted_mw.update({f'route-{name}': {'headers': {'customRequestHeaders': {'X-Cirrus-Route': name}}}
                      for name in PUBLIC})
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
    except (OSError, ParseError) as error:
        return [str(error)]
    prefixes = contract_prefixes()
    found = kubernetes_problems(ingress, middlewares, helm, prefixes)
    if found and found[0].startswith('contracts:'):
        return found
    dynamic = tomllib.loads((GATEWAY / 'check/dynamic.toml').read_text())
    static = tomllib.loads((GATEWAY / 'check/traefik.toml').read_text())
    return found + check_config_problems(dynamic, static, prefixes)


def main():
    found = problems()
    for problem in found:
        print(f'FAIL: {problem}')
    if not found:
        print('PASS: gateway manifests and check config (S03-18)')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
