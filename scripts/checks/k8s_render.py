"""S03-11: lint, render and check the Kubernetes release chart. Python 3.12+, standard library.

    python3 scripts/checks/k8s_render.py [--values FILE] [--release] [--self-test]

Runs the helm pinned in infrastructure/versions.toml in a container (no network, read-only
mount): `helm lint --strict` and `helm template` with the fixture values, then the helper chart
scripts/checks/k8s_yaml2json turns the rendered YAML into JSON, so no YAML library is needed.
The manifests are then checked:

  images     every container image is name:tag@sha256:<digest> and listed in versions.toml
             (a "tbd" placeholder is accepted, except with --release)
  resources  every container has CPU and memory requests and limits
  security   non-root, no privilege escalation, all capabilities dropped, read-only root
             filesystem (Kafka is the one reviewed exception), seccomp RuntimeDefault, no host
             namespaces or hostPath, no Kubernetes API credential mounted
  secrets    no Secret object is rendered; credentials come only from secretKeyRef or as a
             file: a Secret volume is mounted only in an init container, which copies it into
             a read-only, in-memory /run/cirrus/secrets for the service; no other plain env
             value has a credential-like name; tracked fixtures hold no Secret
  settings   the attendance, recognition and recognition-api containers get every setting
             their entry points and Keystone factories read at startup (SERVICE_SETTINGS),
             and none they refuse (FORBIDDEN_SETTINGS); each file the code reads as private
             (owner-only, no symlink) is a credentialFiles copy, never a ConfigMap or a plain
             path (PRIVATE_FILES)
  model      the recognition worker's CIRRUS_RECOGNITION_MODEL_CACHE is a read-only mount of a
             read-only PersistentVolumeClaim, not an empty or writable volume
  topics     the Kafka topic Job creates exactly the S02-11 catalogue (topics.json): each
             topic and its DLQ with their partitions, the replication factor and the config
  autoscale  the S03-13 ScaledObject's target exists, has requests = limits = its per-pod
             budget, and names a fully qualified Kafka address of a rendered Service; placement
             budgets the target at maxReplicaCount
  placement  each workload is on the pool of the VM the architecture plan gives it, and each
             pool's limits fit its VM, counting the capacity reservations; every plan
             component on a worker is rendered or reserved

--self-test renders bad copies of the fixture (one override each) and passes only if every
copy is rejected by the expected stage: helm (schema or template) or this check.
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

ROOT = Path(__file__).resolve().parents[2]
CHART = 'infrastructure/kubernetes/charts/cirrus'
FIXTURES = 'infrastructure/kubernetes/fixtures'
VALUES = f'{FIXTURES}/values-fixture.yaml'
CONVERTER = 'scripts/checks/k8s_yaml2json'
MANIFEST = 'infrastructure/versions.toml'
PLAN = 'infrastructure/architecture/single-host-plan.json'
TOPICS = 'infrastructure/kafka/topics.json'
NAMESPACE = 'cirrus'
POOL_LABEL = 'cirrus.nine11.tech/pool'
# Memory kept free on each worker VM for Ubuntu and the k3s agent.
NODE_RESERVE_MIB = 1024
# Plan component name -> workload name, where the plan uses the product name.
PLAN_ALIASES = {'postgresql': 'postgres'}
# Chart workloads that are parts of a plan component but not named in the plan. Each runs
# next to what it serves; the recognition guest is reserved for worker replicas (S03-13).
CHART_PLACEMENT = {
    'cirrus-recognition-api': 'general',  # the Recognition read API: HTTP only, no model
    'cirrus-kafka-topics': 'general',     # release Job, next to Kafka
    'cirrus-migrations': 'general',       # release Job, next to PostgreSQL
}
RESERVATIONS = 'cirrus-capacity-reservations'
TOPICS_JOB = 'cirrus-kafka-topics'
TIMEOUT = int(os.environ.get('CIRRUS_CI_CHECK_TIMEOUT', '900'))

IMAGE_REF = re.compile(r'^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]+@sha256:[0-9a-f]{64}$')
CREDENTIAL_NAME = re.compile(r'password|passwd|secret|token|credential|api_?key|private_?key', re.I)
WORKLOADS = {'Deployment', 'StatefulSet', 'DaemonSet', 'Job', 'CronJob', 'ReplicaSet', 'Pod'}
# Reviewed exception: the apache/kafka start script writes its generated config under /opt/kafka.
WRITABLE_ROOT = {('cirrus-kafka', 'kafka')}
# credentialFiles: where a service reads its credential copies (see values.yaml).
CREDENTIAL_FILE_DIR = '/run/cirrus/secrets'
# Settings the runnable services read at startup, besides the optional CIRRUS_SAIO_REHEARSAL
# and CIRRUS_RECOGNITION_FACTORY. tests/test_k8s_render.py compares these with the sources.
SCALED_OBJECT = 'infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml'
# The Keystone validator's settings (services/auth/keystone.py _configured_validator), read
# by the identity factory each service loads: live_attendance_validator for attendance,
# recognition_validator for the read API (services/auth/README.md#keystone-integration).
KEYSTONE_SETTINGS = {
    'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_KEYSTONE_CA_FILE',
    'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE',
    'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE',
}
SERVICE_SETTINGS = {
    'cirrus-attendance': KEYSTONE_SETTINGS | {  # services/attendance/__main__.py
        'CIRRUS_ATTENDANCE_AUTH_FACTORY', 'CIRRUS_ATTENDANCE_BIND_HOST', 'CIRRUS_ATTENDANCE_PORT',
        'CIRRUS_ATTENDANCE_PROJECT_ID', 'CIRRUS_DATABASE_DSN_FILE', 'CIRRUS_MAX_PHOTO_BYTES',
        'CIRRUS_SWIFT_CA_FILE', 'CIRRUS_SWIFT_CONTAINER', 'CIRRUS_SWIFT_CREDENTIAL_FILE',
        'CIRRUS_SWIFT_PROJECT_ID', 'CIRRUS_SWIFT_RETENTION_SECONDS', 'CIRRUS_SWIFT_STORAGE_URL',
        'CIRRUS_UPLOAD_CONCURRENCY', 'KAFKA_BOOTSTRAP_SERVERS',
    },
    'cirrus-recognition': {  # services/recognition/consumer.py and runtime.py
        'CIRRUS_MAX_PHOTO_BYTES', 'CIRRUS_RECOGNITION_MODEL_CACHE',
        'CIRRUS_RECOGNITION_SIMILARITY_THRESHOLD', 'CIRRUS_SWIFT_CA_FILE', 'CIRRUS_SWIFT_CONTAINER',
        'CIRRUS_SWIFT_CREDENTIAL_FILE', 'CIRRUS_SWIFT_PROJECT_ID', 'CIRRUS_SWIFT_STORAGE_URL',
        'KAFKA_BOOTSTRAP_SERVERS',
        # Result persistence (docs/decisions/0007-recognition-read-model.md): the consumer
        # opens the store through __main__.results_store(), which reads the DSN file.
        'CIRRUS_RECOGNITION_PERSIST_RESULTS', 'CIRRUS_RECOGNITION_DSN_FILE',
    },
    'cirrus-recognition-api': KEYSTONE_SETTINGS | {  # services/recognition/__main__.py
        'CIRRUS_ATTENDANCE_BASE_URL', 'CIRRUS_ATTENDANCE_CA_FILE',
        # The service's own Keystone credential (services/auth/service_token.py).
        'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE', 'CIRRUS_RECOGNITION_AUTH_FACTORY',
        'CIRRUS_RECOGNITION_BIND_HOST', 'CIRRUS_RECOGNITION_DSN_FILE', 'CIRRUS_RECOGNITION_PORT',
        'CIRRUS_RECOGNITION_PROJECT_ID',
    },
}
# Values a setting must have where the chart sets it.
SETTING_VALUES = {('cirrus-recognition', 'CIRRUS_RECOGNITION_PERSIST_RESULTS'): '1'}
# Settings a workload must not get: the process refuses them in this deployment.
FORBIDDEN_SETTINGS = {
    # Test-only fixed bearer. With CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE the API refuses to
    # start (services/recognition/__main__.py attendance_bearer).
    ('cirrus-recognition-api', 'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE'):
        'test-only; the API takes exactly one of it and CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
}
# Files the code opens as private: regular, owned by the service user, mode 0400/0600, one
# link, no symlink (services/auth/keystone.py _credential and _private_object,
# services/recognition/__main__.py private_text, services/attendance/__main__.py,
# infrastructure/swift/http_adapter.py). A ConfigMap or Secret volume serves each key through
# a symlink, so wherever a workload sets one it must be a credentialFiles copy.
PRIVATE_FILES = {
    'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE',
    'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE', 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
    'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE', 'CIRRUS_DATABASE_DSN_FILE',
    'CIRRUS_RECOGNITION_DSN_FILE', 'CIRRUS_SWIFT_CREDENTIAL_FILE',
}
# The worker loads the pinned models from this folder (services/recognition/runtime.py).
MODEL_WORKLOAD = 'cirrus-recognition'
MODEL_SETTING = 'CIRRUS_RECOGNITION_MODEL_CACHE'

HELM_SCRIPT = r'''set -eu
export HELM_CACHE_HOME=/tmp/helm/cache HELM_CONFIG_HOME=/tmp/helm/config HELM_DATA_HOME=/tmp/helm/data
cat > /tmp/override.yaml
helm lint --strict "$1" -f "$2" -f /tmp/override.yaml >&2
mkdir -p /tmp/convert
cp -R "$3/." /tmp/convert/
helm template cirrus "$1" --namespace "$4" --kube-version "$5" -f "$2" -f /tmp/override.yaml \
    > /tmp/convert/rendered.yaml
helm template convert /tmp/convert
'''


# --- inputs -------------------------------------------------------------------------------

def load_manifest(root):
    return tomllib.loads((Path(root) / MANIFEST).read_text(encoding='utf-8'))


def pinned_images(manifest):
    """(pinned, placeholders): image targets, and placeholders of "tbd" images."""
    pinned, placeholders = set(), set()
    for entry in manifest.get('images', {}).values():
        if not isinstance(entry, dict):
            continue
        if entry.get('status') == 'tbd':
            if entry.get('placeholder'):
                placeholders.add(entry['placeholder'])
        else:
            pinned.add(entry.get('target'))
    return pinned, placeholders


def kube_version(manifest):
    return manifest['kubernetes']['kubectl']['target']


def load_plan(root):
    """{workload name: pool} and {pool: (ram MiB, vCPUs)} from the architecture plan."""
    plan = json.loads((Path(root) / PLAN).read_text(encoding='utf-8'))
    pools = {g['name'].removeprefix('cirrus-'): (g['ram_gib'] * 1024, g['vcpus'])
             for g in plan['guests'] if g['role'] != 'k3s-server'}
    placement = {}
    for component in plan['components']:
        vm = component['placement'].split()[0]
        if vm.startswith('cirrus-') and vm.removeprefix('cirrus-') in pools:
            name = component['name'].lower()
            placement[f'cirrus-{PLAN_ALIASES.get(name, name)}'] = vm.removeprefix('cirrus-')
    return placement, pools


def parse_converted(text):
    """Manifests from the converter chart's output: JSON documents separated by ---."""
    docs = []
    for chunk in re.split(r'(?m)^---[ \t]*$', text):
        body = '\n'.join(line for line in chunk.splitlines() if not line.lstrip().startswith('#'))
        if body.strip():
            docs.append(json.loads(body))
    return docs


# --- quantities ---------------------------------------------------------------------------

MEMORY_UNITS = {'Ki': 1 / 1024, 'Mi': 1, 'Gi': 1024, 'Ti': 1024 ** 2,
                'k': 1000 / 1024 ** 2, 'M': 1000 ** 2 / 1024 ** 2, 'G': 1000 ** 3 / 1024 ** 2}


def mebibytes(value):
    match = re.fullmatch(r'(\d+(?:\.\d+)?)([KMGT]i|[kMG])?', str(value))
    if not match:
        raise ValueError(f'memory quantity "{value}" is not understood')
    number, unit = float(match[1]), match[2]
    return number * MEMORY_UNITS[unit] if unit else number / 1024 ** 2


def millicores(value):
    text = str(value)
    if text.endswith('m'):
        return float(text[:-1])
    return float(text) * 1000


# --- manifest walking ---------------------------------------------------------------------

def pod_spec(doc):
    spec = doc.get('spec') or {}
    if doc.get('kind') == 'Pod':
        return spec
    if doc.get('kind') == 'CronJob':
        spec = (spec.get('jobTemplate') or {}).get('spec') or {}
    return (spec.get('template') or {}).get('spec') or {}


def workloads(docs):
    for doc in docs:
        if doc.get('kind') in WORKLOADS:
            yield doc, doc['metadata']['name'], pod_spec(doc)


def containers(spec):
    for field in ('initContainers', 'containers', 'ephemeralContainers'):
        yield from spec.get(field) or []


# --- checks: each returns a list of problems ----------------------------------------------

def check_images(docs, pinned, placeholders, release=False):
    problems = []
    for _, name, spec in workloads(docs):
        for container in containers(spec):
            where, ref = f'{name}/{container.get("name")}', str(container.get('image', ''))
            if not IMAGE_REF.match(ref) or 'latest' in ref.split('@')[0].lower():
                problems.append(f'{where}: image "{ref}" must be name:tag@sha256:<64 hex>')
            elif ref in placeholders:
                if release:
                    problems.append(f'{where}: image "{ref}" is a placeholder; a release needs the built image')
            elif ref not in pinned:
                problems.append(f'{where}: image "{ref}" is not listed in {MANIFEST}')
    return problems


def check_resources(docs):
    problems = []
    for _, name, spec in workloads(docs):
        for container in containers(spec):
            resources = container.get('resources') or {}
            for kind in ('requests', 'limits'):
                for resource in ('cpu', 'memory'):
                    if not (resources.get(kind) or {}).get(resource):
                        problems.append(f'{name}/{container.get("name")}: no {resource} {kind[:-1]}')
    return problems


def check_security(docs):
    problems = []
    for doc in docs:
        if doc.get('kind') == 'ServiceAccount' and doc.get('automountServiceAccountToken') is not False:
            problems.append(f'ServiceAccount {doc["metadata"]["name"]}: must disable the API credential mount')
    for _, name, spec in workloads(docs):
        pod = spec.get('securityContext') or {}
        if spec.get('automountServiceAccountToken') is not False:
            problems.append(f'{name}: pod must not mount a Kubernetes API credential')
        for field in ('hostNetwork', 'hostPID', 'hostIPC'):
            if spec.get(field):
                problems.append(f'{name}: {field} is not allowed')
        if (pod.get('seccompProfile') or {}).get('type') != 'RuntimeDefault':
            problems.append(f'{name}: pod seccompProfile must be RuntimeDefault')
        for volume in spec.get('volumes') or []:
            if 'hostPath' in volume:
                problems.append(f'{name}: hostPath volume "{volume.get("name")}" is not allowed')
        for container in containers(spec):
            where = f'{name}/{container.get("name")}'
            context = container.get('securityContext') or {}

            def setting(key):
                return context[key] if key in context else pod.get(key)
            if setting('runAsNonRoot') is not True:
                problems.append(f'{where}: runAsNonRoot must be true')
            if setting('runAsUser') == 0:
                problems.append(f'{where}: runAsUser must not be 0')
            if context.get('allowPrivilegeEscalation') is not False:
                problems.append(f'{where}: allowPrivilegeEscalation must be false')
            if context.get('privileged'):
                problems.append(f'{where}: privileged is not allowed')
            capabilities = context.get('capabilities') or {}
            if 'ALL' not in (capabilities.get('drop') or []) or capabilities.get('add'):
                problems.append(f'{where}: capabilities must drop ALL and add none')
            if context.get('readOnlyRootFilesystem') is not True and (name, container.get('name')) not in WRITABLE_ROOT:
                problems.append(f'{where}: readOnlyRootFilesystem must be true')
    return problems


def check_secrets(docs):
    problems = []
    for doc in docs:
        if doc.get('kind') == 'Secret':
            what = 'with data' if doc.get('data') or doc.get('stringData') else 'object'
            problems.append(f'Secret {doc["metadata"]["name"]}: the chart must not render a Secret {what}; '
                            'reference an existing one')
    for _, name, spec in workloads(docs):
        for container in containers(spec):
            where = f'{name}/{container.get("name")}'
            for env in container.get('env') or []:
                source = env.get('valueFrom') or {}
                if ('value' in env and CREDENTIAL_NAME.search(env.get('name', ''))
                        and not credential_file_path(env.get('value'))):
                    problems.append(f'{where}: env {env["name"]} looks like a credential but has a plain value')
                if 'valueFrom' in env and CREDENTIAL_NAME.search(env.get('name', '')) and 'secretKeyRef' not in source:
                    problems.append(f'{where}: env {env["name"]} must come from a secretKeyRef')
                if 'secretKeyRef' in source:
                    ref = source['secretKeyRef'] or {}
                    if not (ref.get('name') and ref.get('key')):
                        problems.append(f'{where}: env {env.get("name")} secretKeyRef needs name and key')
                    if ref.get('optional'):
                        problems.append(f'{where}: env {env.get("name")} secretKeyRef must not be optional')
            for source in container.get('envFrom') or []:
                if 'secretRef' in source:
                    problems.append(f'{where}: envFrom secretRef imports every key; use secretKeyRef per variable')
        for volume in spec.get('volumes') or []:
            if 'secret' in volume and not (volume['secret'] or {}).get('secretName'):
                problems.append(f'{name}: secret volume "{volume.get("name")}" needs a secretName')
    return problems


def credential_file_path(value):
    return isinstance(value, str) and value.startswith(CREDENTIAL_FILE_DIR + '/') and '..' not in value


def check_credential_files(docs):
    """A Secret volume reaches only init containers. A service that reads a credential file
    gets it from a read-only, in-memory CREDENTIAL_FILE_DIR the init container filled."""
    problems = []
    for _, name, spec in workloads(docs):
        volumes = {volume.get('name'): volume for volume in spec.get('volumes') or []}
        for field in ('containers', 'ephemeralContainers'):
            for container in spec.get(field) or []:
                where = f'{name}/{container.get("name")}'
                mounts = container.get('volumeMounts') or []
                for mount in mounts:
                    if 'secret' in (volumes.get(mount.get('name')) or {}):
                        problems.append(f'{where}: mounts Secret volume "{mount.get("name")}" directly; '
                                        'only the init container may, to copy it into ' + CREDENTIAL_FILE_DIR)
                for env in container.get('env') or []:
                    if not credential_file_path(env.get('value')):
                        continue
                    mount = next((m for m in mounts if m.get('mountPath') == CREDENTIAL_FILE_DIR), None)
                    volume = volumes.get((mount or {}).get('name')) or {}
                    if (mount is None or mount.get('readOnly') is not True
                            or (volume.get('emptyDir') or {}).get('medium') != 'Memory'):
                        problems.append(f'{where}: env {env.get("name")} must point into a read-only, '
                                        f'in-memory emptyDir mounted at {CREDENTIAL_FILE_DIR}')
    return problems


def check_service_settings(docs):
    problems = []
    for _, name, spec in workloads(docs):
        required = SERVICE_SETTINGS.get(name)
        if not required:
            continue
        given = {env.get('name') for container in spec.get('containers') or []
                 for env in container.get('env') or []}
        missing = sorted(required - given)
        if missing:
            problems.append(f'{name}: missing settings its entry point reads: {", ".join(missing)}')
        values = {env.get('name'): env.get('value') for container in spec.get('containers') or []
                  for env in container.get('env') or []}
        for (workload, setting), wanted in SETTING_VALUES.items():
            if workload == name and setting in values and values[setting] != wanted:
                problems.append(f'{name}: {setting}={values[setting]!r}, expected {wanted!r}')
        for (workload, setting), why in FORBIDDEN_SETTINGS.items():
            if workload == name and setting in values:
                problems.append(f'{name}: {setting} must not be set: {why}')
    return problems


def check_private_files(docs):
    """Each PRIVATE_FILES setting points at a credentialFiles copy (check_credential_files
    proves the copy sits on the read-only, in-memory folder), never at a mounted ConfigMap."""
    problems = []
    for _, name, spec in workloads(docs):
        for container in containers(spec):
            for env in container.get('env') or []:
                if env.get('name') in PRIVATE_FILES and not credential_file_path(env.get('value')):
                    problems.append(f'{name}/{container.get("name")}: {env["name"]} must be a '
                                    f'credentialFiles copy in {CREDENTIAL_FILE_DIR}; the service refuses '
                                    'a ConfigMap, a Secret volume or any symlink')
    return problems


def check_model_cache(docs):
    """The worker's model folder is a read-only PersistentVolumeClaim the operator filled."""
    problems = []
    for _, name, spec in workloads(docs):
        if name != MODEL_WORKLOAD:
            continue
        volumes = {volume.get('name'): volume for volume in spec.get('volumes') or []}
        for container in spec.get('containers') or []:
            path = next((e.get('value') for e in container.get('env') or [] if e.get('name') == MODEL_SETTING),
                        None)
            if path is None:
                continue
            mount = next((m for m in container.get('volumeMounts') or [] if m.get('mountPath') == path), None)
            claim = (volumes.get((mount or {}).get('name')) or {}).get('persistentVolumeClaim') or {}
            if (mount is None or mount.get('readOnly') is not True or not claim.get('claimName')
                    or claim.get('readOnly') is not True):
                problems.append(f'{name}/{container.get("name")}: {MODEL_SETTING}={path} must be a read-only '
                                'mount of a read-only PersistentVolumeClaim holding the pinned models '
                                '(modelCache.claimName)')
    return problems


def expected_topics(root):
    """(lines "name partitions", replication factor, config) from the S02-11 catalogue."""
    catalogue = json.loads((Path(root) / TOPICS).read_text(encoding='utf-8'))
    lines = []
    for topic in catalogue['topics']:
        lines += [f"{topic['name']} {topic['partitions']}", f"{topic['dlq']} {catalogue['dlq_partitions']}"]
    return lines, catalogue['replication_factor'], dict(catalogue['config'])


def check_topics(root, docs):
    jobs = [d for d in docs if d.get('kind') == 'Job' and d['metadata']['name'] == TOPICS_JOB]
    maps = [d for d in docs if d.get('kind') == 'ConfigMap' and d['metadata']['name'] == TOPICS_JOB]
    if not jobs or not maps:
        return [f'{TOPICS_JOB}: the topic Job and its ConfigMap must be rendered']
    lines, replication, config = expected_topics(root)
    problems = []
    found = [line for line in (maps[0].get('data') or {}).get('topics.txt', '').splitlines() if line.strip()]
    if found != lines:
        problems.append(f'{TOPICS_JOB}: topics {found} differ from {TOPICS} {lines}')
    script = ' '.join(a for c in pod_spec(jobs[0]).get('containers') or [] for a in c.get('args') or [])
    if f'--replication-factor {replication}' not in script:
        problems.append(f'{TOPICS_JOB}: replication factor must be {replication} ({TOPICS})')
    given = dict(item.split('=', 1) for item in re.findall(r'--config "([^"]+)"', script))
    if given != config:
        problems.append(f'{TOPICS_JOB}: topic config {given} differs from {TOPICS} {config}')
    return problems


def reservations(docs):
    """{name: (pool, memory MiB, CPU millicores)} from the capacity ConfigMap."""
    out = {}
    for doc in docs:
        if doc.get('kind') == 'ConfigMap' and doc['metadata']['name'] == RESERVATIONS:
            for name, text in (doc.get('data') or {}).items():
                fields = dict(part.split('=', 1) for part in text.split())
                out[name] = (fields.get('pool'), mebibytes(fields.get('memory', '0')),
                             millicores(fields.get('cpu', '0')))
    return out


def check_fixture_files(root):
    """Tracked fixtures are values, never manifests that carry a Secret."""
    problems = []
    for path in sorted((Path(root) / FIXTURES).rglob('*')):
        if path.is_file() and re.search(r'(?m)^\s*kind:\s*["\']?Secret\b', path.read_text(encoding='utf-8')):
            problems.append(f'{path.relative_to(root)}: holds a Secret object; fixtures reference Secrets only')
    return problems


def pod_quantity(spec, kind, key, convert):
    """One pod's effective request or limit, as the scheduler computes it.

    Init containers run one at a time before the app containers. A sidecar (an init container
    with restartPolicy Always) keeps running, so it adds to every later init container and to
    the steady state. The pod needs the larger of the init peak and the steady state, plus
    spec.overhead when a RuntimeClass sets one.
    """
    def value(container):
        return convert(((container.get('resources') or {}).get(kind) or {}).get(key, 0))

    sidecars = peak = 0.0
    for container in spec.get('initContainers') or []:
        if container.get('restartPolicy') == 'Always':
            sidecars += value(container)
            peak = max(peak, sidecars)
        else:
            peak = max(peak, sidecars + value(container))
    steady = sidecars + sum(value(container) for container in spec.get('containers') or [])
    return max(peak, steady) + convert((spec.get('overhead') or {}).get(key, 0))


def load_scaled_object(root):
    """The S03-13 ScaledObject (JSON, so it needs no YAML library), or None before it exists."""
    path = Path(root) / SCALED_OBJECT
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None


def check_autoscaling_handoff(docs, scaled):
    if scaled is None:
        return []
    spec = scaled.get('spec') or {}
    target = (spec.get('scaleTargetRef') or {}).get('name')
    notes = (scaled.get('metadata') or {}).get('annotations') or {}
    found = [(doc, pod) for doc, name, pod in workloads(docs) if name == target and doc.get('kind') == 'Deployment']
    if not found:
        return [f'ScaledObject {target}: no Deployment of that name is rendered']
    problems, (_, pod) = [], found[0]
    container = (pod.get('containers') or [{}])[0]
    where = f'{target}/{container.get("name")}'
    resources = container.get('resources') or {}
    budget = {'cpu': (millicores, float(notes.get('autoscaling.cirrus/pod-cpu-millicores', 'nan')), 'm'),
              'memory': (mebibytes, float(notes.get('autoscaling.cirrus/pod-memory-mib', 'nan')), 'Mi')}
    for key, (convert, expected, unit) in budget.items():
        for kind in ('requests', 'limits'):
            value = (resources.get(kind) or {}).get(key)
            try:
                matches = value is not None and convert(value) == expected
            except ValueError:
                matches = False
            if not matches:
                problems.append(f'{where}: {kind} {key} {value} must equal the ScaledObject budget '
                                f'{expected:.0f}{unit} (S03-13)')
    env = {e.get('name'): e.get('value') for e in container.get('env') or []}
    services = {doc['metadata']['name']: {p.get('port') for p in (doc.get('spec') or {}).get('ports') or []}
                for doc in docs if doc.get('kind') == 'Service'}
    for trigger in spec.get('triggers') or []:
        variable = (trigger.get('metadata') or {}).get('bootstrapServersFromEnv')
        if not variable:
            continue
        value = env.get(variable)
        for address in (value or '').split(',') or ['']:
            match = re.fullmatch(r'([a-z0-9-]+)\.' + NAMESPACE + r'\.svc\.cluster\.local:([0-9]+)', address)
            if not match or int(match[2]) not in services.get(match[1], set()):
                problems.append(f'{where}: env {variable}={value} must be <service>.{NAMESPACE}.svc.cluster.local:<port> '
                                'of a rendered Service; KEDA resolves it from its own namespace')
                break
    return problems


def check_placement(docs, placement, pools, scaled=None):
    """Per-pool budget. A ScaledObject target counts at maxReplicaCount, its scaled-out size.
    Reservations count like a workload; a plan component on a worker must be one or the other."""
    problems = []
    plan_names = set(placement)
    placement = {**placement, **{k: v for k, v in CHART_PLACEMENT.items() if k not in placement}}
    spec = (scaled or {}).get('spec') or {}
    scaled_to = {(spec.get('scaleTargetRef') or {}).get('name'): spec.get('maxReplicaCount', 1)} if scaled else {}
    used = {pool: [0.0, 0.0] for pool in pools}  # memory limit MiB, CPU request millicores
    for doc, name, spec in workloads(docs):
        expected = placement.get(name)
        actual = (spec.get('nodeSelector') or {}).get(POOL_LABEL)
        if expected is None:
            problems.append(f'{name}: not placed in {PLAN}; add it there first')
            continue
        if actual != expected:
            problems.append(f'{name}: nodeSelector {POOL_LABEL}={actual} but the plan places it on cirrus-{expected}')
            continue
        replicas = max((doc.get('spec') or {}).get('replicas', 1), scaled_to.get(name, 0))
        try:
            used[expected][0] += replicas * pod_quantity(spec, 'limits', 'memory', mebibytes)
            used[expected][1] += replicas * pod_quantity(spec, 'requests', 'cpu', millicores)
        except ValueError as error:
            problems.append(f'{name}: {error}')
    try:
        reserved = reservations(docs)
    except ValueError as error:
        reserved = {}
        problems.append(f'{RESERVATIONS}: {error}')
    rendered = {name for _, name, _ in workloads(docs)}
    for short, (pool, memory, cpu) in reserved.items():
        name = f'cirrus-{short}'
        if name in rendered:
            problems.append(f'{RESERVATIONS}: {short} is reserved and also rendered')
        elif placement.get(name) != pool:
            problems.append(f'{RESERVATIONS}: {short} on pool {pool}, but the plan places it on '
                            f'cirrus-{placement.get(name)}')
        else:
            used[pool][0] += memory
            used[pool][1] += cpu
    for name in sorted(plan_names - rendered - {f'cirrus-{short}' for short in reserved}):
        problems.append(f'{name}: placed on cirrus-{placement[name]} by {PLAN} but neither rendered '
                        f'nor reserved')
    for pool, (memory, cpu) in used.items():
        ram, vcpus = pools[pool]
        if memory > ram - NODE_RESERVE_MIB:
            problems.append(f'pool {pool}: memory limits {memory:.0f} MiB exceed cirrus-{pool} '
                            f'{ram} MiB minus {NODE_RESERVE_MIB} MiB reserve')
        if cpu > vcpus * 1000:
            problems.append(f'pool {pool}: CPU requests {cpu:.0f}m exceed cirrus-{pool} {vcpus} vCPUs')
    return problems


def check_manifests(root, docs, release=False):
    manifest = load_manifest(root)
    pinned, placeholders = pinned_images(manifest)
    placement, pools = load_plan(root)
    scaled = load_scaled_object(root)
    if not any(True for _ in workloads(docs)):
        return ['render produced no workload']
    return (check_images(docs, pinned, placeholders, release) + check_resources(docs)
            + check_credential_files(docs) + check_private_files(docs) + check_service_settings(docs)
            + check_model_cache(docs) + check_topics(root, docs)
            + check_autoscaling_handoff(docs, scaled)
            + check_security(docs) + check_secrets(docs) + check_placement(docs, placement, pools, scaled))


# --- helm in a container ------------------------------------------------------------------

def helm(root, values=VALUES, override=None):
    """(exit status, stdout, stderr) of lint + template + convert in the pinned helm image."""
    manifest = load_manifest(root)
    image = manifest['images']['helm']['target']
    command = ['docker', 'run', '--rm', '-i', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', '65534:65534',
               '--tmpfs', '/tmp:rw,size=64m', '-v', f'{Path(root).resolve()}:/src:ro', '-w', '/src',
               '--entrypoint', 'sh', image, '-c', HELM_SCRIPT, 'helm',
               CHART, values, CONVERTER, NAMESPACE, kube_version(manifest)]
    try:
        result = subprocess.run(command, input=json.dumps(override or {}), capture_output=True,
                                text=True, check=False, timeout=TIMEOUT)
    except FileNotFoundError:
        return 127, '', 'docker is not installed'
    except subprocess.TimeoutExpired:
        return 124, '', f'timed out after {TIMEOUT} s'
    return result.returncode, result.stdout, result.stderr


def render_and_check(root, values=VALUES, override=None, release=False):
    """('helm', problems) when helm fails, else ('check', problems)."""
    status, out, err = helm(root, values, override)
    if status:
        return 'helm', [f'helm (exit {status}): {err.strip()[-2000:]}']
    try:
        docs = parse_converted(out)
    except ValueError as error:
        return 'helm', [f'converter output is not JSON: {error}']
    return 'check', check_manifests(root, docs, release)


# Each bad copy changes one thing in the fixture. It must be rejected by the given stage, with
# a problem that contains the given text (so it fails for the intended reason).
MUTATIONS = (
    ('image without digest', 'helm', 'services/auth/image',
     {'services': {'auth': {'image': 'ghcr.io/nine11-tech/cirrus-auth:0.1.0'}}}),
    ('image not in versions.toml', 'check', 'cirrus-postgres/postgres: image',
     {'postgres': {'image': 'postgres:18.7-trixie@sha256:' + '1' * 64}}),
    ('floating latest tag', 'check', 'cirrus-kafka/kafka: image',
     {'kafka': {'image': 'apache/kafka:latest@sha256:' + '2' * 64}}),
    ('no memory limit', 'helm', 'services/students/resources/limits',
     {'services': {'students': {'resources': {'limits': {'memory': None}}}}}),
    ('no resources at all', 'helm', '/kafka',
     {'kafka': {'resources': None}}),
    ('credential in plain env', 'helm', 'env CIRRUS_DB_PASSWORD looks like a credential',
     {'services': {'attendance': {'env': {'CIRRUS_DB_PASSWORD': 'x'}}}}),
    ('secret reference without key', 'helm', 'secretEnv/CIRRUS_DB_PASSWORD',
     {'services': {'notifications': {'secretEnv': {'CIRRUS_DB_PASSWORD': {'key': None}}}}}),
    ('service on the wrong VM', 'check', 'cirrus-recognition: nodeSelector',
     {'services': {'recognition': {'pool': 'general'}}}),
    ('general pool over budget', 'check', 'pool general: memory limits',
     {'services': {'attendance': {'replicas': 12}}}),
    ('services as root', 'helm', 'serviceSecurity/runAsUser',
     {'serviceSecurity': {'runAsUser': 0}}),
    ('postgres as root', 'helm', '/postgres/uid',
     {'postgres': {'uid': 0}}),
    ('autoscaling before S03-13', 'helm', 'reserved for S03-13',
     {'services': {'recognition': {'autoscaling': {'enabled': True}}}}),
    ('ingress before S03-18', 'helm', 'reserved for S03-18',
     {'services': {'auth': {'ingress': {'enabled': True}}}}),
    ('deployment input left empty', 'helm', 'env CIRRUS_SWIFT_STORAGE_URL is a deployment input',
     {'services': {'recognition': {'env': {'CIRRUS_SWIFT_STORAGE_URL': ''}}}}),
    ('secret file without key', 'helm', 'credentialFiles/CIRRUS_SWIFT_CREDENTIAL_FILE',
     {'services': {'attendance': {'credentialFiles': {'CIRRUS_SWIFT_CREDENTIAL_FILE': {'key': None}}}}}),
    ('setting both plain and as a file', 'helm', 'CIRRUS_SWIFT_CA_FILE is set twice',
     {'services': {'recognition': {'env': {'CIRRUS_SWIFT_CA_FILE': '/etc/ssl/ca.pem'}}}}),
    ('a setting the service reads is missing', 'check', 'cirrus-attendance: missing settings',
     {'services': {'attendance': {'configFiles': None}}}),
    ('recognition sized apart from S03-13', 'check', 'must equal the ScaledObject budget',
     {'services': {'recognition': {'resources': {'limits': {'memory': '2Gi'}}}}}),
    ('short Kafka name KEDA cannot resolve', 'check', 'env KAFKA_BOOTSTRAP_SERVERS=cirrus-kafka:9092 must be',
     {'services': {'recognition': {'env': {'KAFKA_BOOTSTRAP_SERVERS': 'cirrus-kafka:9092'}}}}),
    ('init container over budget', 'check', 'pool general: memory limits',
     {'credentialFileInstaller': {'resources': {'requests': {'cpu': '10m', 'memory': '16Mi'},
                                                'limits': {'cpu': '100m', 'memory': '8Gi'}}}}),
    ('result persistence turned off', 'check', 'CIRRUS_RECOGNITION_PERSIST_RESULTS=',
     {'services': {'recognition': {'env': {'CIRRUS_RECOGNITION_PERSIST_RESULTS': '0'}}}}),
    ('persistence without its DSN file', 'check', 'cirrus-recognition: missing settings',
     {'services': {'recognition': {'credentialFiles': {'CIRRUS_RECOGNITION_DSN_FILE': None}}}}),
    ('read API without its Attendance CA', 'check', 'cirrus-recognition-api: missing settings',
     {'services': {'recognition-api': {'configFiles': None}}}),
    ('read API on the recognition guest', 'check', 'cirrus-recognition-api: nodeSelector',
     {'services': {'recognition-api': {'pool': 'recognition'}}}),
    ('a topic left out', 'check', 'differ from infrastructure/kafka/topics.json',
     {'kafkaTopics': {'topics': [{'name': 'photo.stored', 'partitions': 6}]}}),
    ('wrong partition count', 'check', 'differ from infrastructure/kafka/topics.json',
     {'kafkaTopics': {'topics': [{'name': t, 'partitions': 1} for t in (
         'photo.stored', 'photo.stored.recognition.dlq', 'recognition.completed',
         'recognition.completed.attendance.dlq', 'attendance.generated',
         'attendance.generated.notifications-dispatch.dlq', 'notification.requested',
         'notification.requested.notifications-delivery.dlq')]}}),
    ('topic retention changed', 'check', 'topic config',
     {'kafkaTopics': {'config': {'retention.ms': '86400000'}}}),
    ('topic Job turned off', 'check', 'the topic Job and its ConfigMap must be rendered',
     {'kafkaTopics': {'enabled': False}}),
    ('migrations without an image', 'helm', 'migrations',
     {'migrations': {'image': None}}),
    ('teacher-web reservation dropped', 'check', 'cirrus-teacher-web: placed on cirrus-general',
     {'reservations': {'teacher-web': None}}),
    ('reservation over budget', 'check', 'pool general: memory limits',
     {'reservations': {'observability': {'pool': 'general', 'cpu': '100m', 'memory': '2Gi'}}}),
    ('module scopes from a ConfigMap', 'check',
     'cirrus-attendance/attendance: CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE must be a credentialFiles copy',
     {'services': {'attendance': {
         'credentialFiles': {'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': None},
         'configFiles': {'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': {'configMap': 'cirrus-module-scopes',
                                                                  'key': 'module-scopes.json'}}}}}),
    ('service map from a ConfigMap', 'check',
     'cirrus-recognition-api/recognition-api: CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE must be a credentialFiles copy',
     {'services': {'recognition-api': {
         'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': None},
         'configFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': {'configMap': 'cirrus-service-identities',
                                                                     'key': 'service-identities.json'}}}}}),
    ('validation credential from a ConfigMap', 'check',
     'cirrus-attendance/attendance: CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE must be a credentialFiles copy',
     {'services': {'attendance': {
         'credentialFiles': {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': None},
         'configFiles': {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': {'configMap': 'cirrus-keystone-validation',
                                                                        'key': 'credential.json'}}}}}),
    ('read API service credential from a ConfigMap', 'check',
     'cirrus-recognition-api/recognition-api: CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE must be a credentialFiles copy',
     {'services': {'recognition-api': {
         'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': None},
         'configFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': {'configMap': 'cirrus-recognition-keystone',
                                                                     'key': 'credential.json'}}}}}),
    ('attendance without the service map', 'check',
     'cirrus-attendance: missing settings its entry point reads: CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE',
     {'services': {'attendance': {'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': None}}}}),
    ('read API without the module scopes', 'check',
     'cirrus-recognition-api: missing settings its entry point reads: CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE',
     {'services': {'recognition-api': {'credentialFiles': {'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': None}}}}),
    ('read API without its service credential', 'check',
     'cirrus-recognition-api: missing settings its entry point reads: CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
     {'services': {'recognition-api': {'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': None}}}}),
    ('attendance without the Keystone CA', 'check',
     'cirrus-attendance: missing settings its entry point reads: CIRRUS_KEYSTONE_CA_FILE',
     {'services': {'attendance': {'configFiles': {'CIRRUS_KEYSTONE_CA_FILE': None}}}}),
    ('Keystone service project left empty', 'helm',
     'env CIRRUS_KEYSTONE_SERVICE_PROJECT_ID is a deployment input',
     {'services': {'recognition-api': {'env': {'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': ''}}}}),
    ('read API with the test-only bearer too', 'check',
     'cirrus-recognition-api: CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE must not be set',
     {'services': {'recognition-api': {'credentialFiles': {'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE': {
         'name': 'cirrus-recognition-attendance-bearer', 'key': 'bearer'}}}}}),
    ('model cache without its volume', 'check',
     'cirrus-recognition/recognition: CIRRUS_RECOGNITION_MODEL_CACHE=/var/cache/cirrus-models must be a read-only',
     {'services': {'recognition': {'modelCache': None}}}),
    ('model cache without a claim name', 'helm', 'modelCache',
     {'services': {'recognition': {'modelCache': {'claimName': None}}}}),
    ('model cache with emptyDir settings', 'helm', 'modelCache',
     {'services': {'recognition': {'modelCache': {'sizeLimit': '1Gi'}}}}),
)


def self_test(root):
    problems = []
    stage, found = render_and_check(root)
    if found:
        problems.append(f'baseline fixture fails ({stage}): ' + '; '.join(found))
    for label, expected, reason, override in MUTATIONS:
        stage, found = render_and_check(root, override=override)
        if not found:
            problems.append(f'bad copy "{label}" was accepted')
        elif stage != expected or not any(reason in problem for problem in found):
            problems.append(f'bad copy "{label}" was rejected by {stage} without "{reason}" '
                            f'(expected {expected}): {found[0][:500]}')
        else:
            print(f'  rejected as expected ({stage}): {label}')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--values', default=VALUES, help='values file, relative to the root')
    parser.add_argument('--release', action='store_true', help='reject placeholder images')
    parser.add_argument('--self-test', action='store_true', help='also prove each bad copy is rejected')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    problems = check_fixture_files(root)
    _, found = render_and_check(root, args.values, release=args.release)
    problems += found
    if args.self_test:
        problems += self_test(root)
    print('\n'.join(problems) if problems else
          'PASS: helm lint and template; pinned images, limits, hardening, secret references, placement')
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
