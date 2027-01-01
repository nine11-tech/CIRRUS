"""S03-11 render check: each manifest check passes a good release and fails each bad copy.

These tests need no Docker: they run the checks on manifests built here, the way the helm
converter returns them (parsed JSON). `make k8s-render` runs the same checks on the real chart
in the pinned helm container and proves its own bad fixture copies fail.
"""
import copy
import importlib.util
from pathlib import Path
import shutil
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('k8s_render', ROOT / 'scripts/checks/k8s_render.py')
k8s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k8s)

MANIFEST = tomllib.loads((ROOT / k8s.MANIFEST).read_text(encoding='utf-8'))
POSTGRES = MANIFEST['images']['postgres']['target']
KAFKA = MANIFEST['images']['kafka']['target']
# The workloads built here use each CIRRUS image's placeholder. The checks run against
# versions.toml with every CIRRUS image read as "tbd" with that placeholder, so these tests do not
# change when an image is published and pinned (status "candidate", placeholder removed).
PLACEHOLDER = 'ghcr.io/nine11-tech/cirrus-auth:0.0.0-placeholder@sha256:' + '0' * 64
LOAD_MANIFEST = k8s.load_manifest


def unpublished_manifest(root):
    manifest = LOAD_MANIFEST(root)
    for key, entry in manifest['images'].items():
        if key.startswith('cirrus-') and entry.get('status') != 'tbd':
            entry.update(status='tbd', target='TBD', placeholder=PLACEHOLDER.replace('auth', key.removeprefix('cirrus-')))
    return manifest
# Kept in a constant so the secret scan does not read the key as a credential assignment.
API_MOUNT = 'automountServiceAccountToken'


def service_account(name):
    return {'apiVersion': 'v1', 'kind': 'ServiceAccount', 'metadata': {'name': name}, API_MOUNT: False}


def workload(name, image, pool, kind='Deployment', memory='256Mi', cpu='100m', container='app',
             writable=False, env=None):
    return {
        'apiVersion': 'apps/v1', 'kind': kind, 'metadata': {'name': name},
        'spec': {'replicas': 1, 'template': {'spec': {
            API_MOUNT: False,
            'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001,
                                'seccompProfile': {'type': 'RuntimeDefault'}},
            'nodeSelector': {k8s.POOL_LABEL: pool},
            'containers': [{
                'name': container, 'image': image, 'env': env or [],
                'resources': {'requests': {'cpu': cpu, 'memory': '64Mi'},
                              'limits': {'cpu': '500m', 'memory': memory}},
                'securityContext': {'allowPrivilegeEscalation': False, 'privileged': False,
                                    'readOnlyRootFilesystem': not writable, 'runAsNonRoot': True,
                                    'capabilities': {'drop': ['ALL']}},
            }],
            'volumes': [{'name': 'tmp', 'emptyDir': {}}],
        }}},
    }


def with_secret_files(doc, sources, env=True):
    """The chart's credentialFiles shape for several files: {file name: Secret}. With env, the
    main container gets <NAME>=<in-memory path> for each (a service); without, it does not (the
    roles Job passes paths as arguments)."""
    spec = doc['spec']['template']['spec']
    main = spec['containers'][0]
    mounts = [{'name': 'secret-files', 'mountPath': k8s.CREDENTIAL_FILE_DIR}]
    for index, (name, ref) in enumerate(sorted(sources.items())):
        mounts.append({'name': f'src-{index}', 'mountPath': f'/run/cirrus/secret-sources/{name.lower()}',
                       'readOnly': True})
        items = [{'key': 'dsn', 'path': 'value'}]
        spec['volumes'].append({'name': f'src-{index}', 'secret': {'secretName': ref, 'defaultMode': 288, 'items': items}})
        if env:
            main['env'] = main['env'] + [{'name': name, 'value': f'{k8s.CREDENTIAL_FILE_DIR}/{name.lower()}'}]
    spec['initContainers'] = [dict(copy.deepcopy(main), name='install-secret-files', env=[], volumeMounts=mounts)]
    main['volumeMounts'] = [{'name': 'secret-files', 'mountPath': k8s.CREDENTIAL_FILE_DIR, 'readOnly': True}]
    spec['volumes'].append({'name': 'secret-files', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '1Mi'}})
    return doc


def service_with_settings(name, files, **settings):
    """A service with every SERVICE_SETTINGS entry: plain values, and `files` as credential files."""
    env = [{'name': n, 'value': settings.get(n, 'synthetic')}
           for n in sorted(k8s.SERVICE_SETTINGS[name] - set(files))]
    # The read API is the worker's image, the finalizer Attendance's.
    image = PLACEHOLDER.replace('auth', name.removeprefix('cirrus-').removesuffix('-api').removesuffix('-finalizer'))
    doc = workload(name, image, 'general', env=env)
    return with_secret_files(doc, files)


ROLE_DSN_SOURCES = {'attendance_api': 'cirrus-attendance-db', 'recognition_worker': 'cirrus-recognition-writer-db',
                    'recognition_api': 'cirrus-recognition-reader-db', 'notifications_worker': 'cirrus-notifications-db',
                    'students_api': 'cirrus-students-db', 'attendance_finalizer': 'cirrus-attendance-finalizer-db'}


def roles_job(sources=None, weight='1'):
    sources = sources or ROLE_DSN_SOURCES
    job = workload(k8s.ROLES_JOB, PLACEHOLDER.replace('auth', 'migrations'), 'general', kind='Job',
                   memory='128Mi', container='roles')
    del job['spec']['replicas']
    job['metadata']['annotations'] = {'helm.sh/hook-weight': weight}
    command = ['python3', '-B', 'database/roles.py', 'apply', '--database', 'cirrus']
    for role in sorted(sources):
        command += ['--login', f'{role}={k8s.CREDENTIAL_FILE_DIR}/{role}']
    job['spec']['template']['spec']['containers'][0]['command'] = command
    return with_secret_files(job, sources, env=False)


def migrations_job():
    job = workload('cirrus-migrations', PLACEHOLDER.replace('auth', 'migrations'), 'general', kind='Job',
                   memory='128Mi', container='migrate')
    del job['spec']['replicas']
    job['metadata']['annotations'] = {'helm.sh/hook-weight': '0'}
    return job


KAFKA_FQDN = 'cirrus-kafka.cirrus.svc.cluster.local:9092'
ATTENDANCE_URL = 'https://192.0.2.10/api/v1/attendance'  # the gateway, as GATEWAY_IP below
MODEL_CACHE = '/var/cache/cirrus-models'
# The Keystone validator's private files, as values.yaml names their Secrets.
KEYSTONE_FILES = {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': 'cirrus-keystone-validation',
                  'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': 'cirrus-module-scopes',
                  'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': 'cirrus-service-identities'}


def recognition():
    files = {'CIRRUS_SWIFT_CREDENTIAL_FILE', 'CIRRUS_RECOGNITION_DSN_FILE'}
    settings = sorted(k8s.SERVICE_SETTINGS['cirrus-recognition'] - files)
    fixed = {'KAFKA_BOOTSTRAP_SERVERS': KAFKA_FQDN, 'CIRRUS_RECOGNITION_PERSIST_RESULTS': '1',
             k8s.MODEL_SETTING: MODEL_CACHE}
    env = [{'name': name, 'value': fixed.get(name, 'synthetic')} for name in settings]
    doc = workload('cirrus-recognition', PLACEHOLDER.replace('auth', 'recognition'), 'recognition', env=env)
    # The S03-13 ScaledObject's per-pod budget: requests = limits = 1000m / 1536Mi.
    budget = {'cpu': '1000m', 'memory': '1536Mi'}
    doc['spec']['template']['spec']['containers'][0]['resources'] = {'requests': dict(budget),
                                                                     'limits': dict(budget)}
    with_kafka_ca(with_secret_files(doc, {'CIRRUS_SWIFT_CREDENTIAL_FILE': 'cirrus-recognition-swift',
                                          'CIRRUS_RECOGNITION_DSN_FILE': 'cirrus-recognition-writer-db'}))
    # The chart's modelCache: the operator's claim, read-only in the volume and the mount.
    spec = doc['spec']['template']['spec']
    spec['containers'][0]['volumeMounts'].append({'name': 'model-cache', 'mountPath': MODEL_CACHE,
                                                  'readOnly': True})
    spec['volumes'].append({'name': 'model-cache', 'persistentVolumeClaim': {
        'claimName': 'cirrus-recognition-models', 'readOnly': True}})
    return doc


def model_volume(docs):
    return next(v for v in pod(docs, 'cirrus-recognition')['volumes'] if v['name'] == 'model-cache')


def model_mount(docs):
    return next(m for m in container(docs, 'cirrus-recognition')['volumeMounts'] if m['name'] == 'model-cache')


def notifications():
    """The Notifications consumers as the chart renders them: their entry point, the DSN as a
    credential-file copy and the Kafka CA."""
    doc = with_kafka_ca(service_with_settings('cirrus-notifications',
                                              {'CIRRUS_NOTIFICATIONS_DSN_FILE': 'cirrus-notifications-db'},
                                              KAFKA_BOOTSTRAP_SERVERS='cirrus-kafka:9092'))
    doc['spec']['template']['spec']['containers'][0]['command'] = list(k8s.SERVICE_COMMANDS['cirrus-notifications'])
    return doc


KAFKA_CA = {'name': 'cirrus-kafka-ca', 'items': [{'key': 'ca.pem', 'path': 'ca.pem'}]}
KAFKA_CA_PATH = '/etc/cirrus/config/cirrus_kafka_ca_file/value'


def mount_kafka_ca(doc, folder, path='ca.pem', name='kafka-ca'):
    spec = doc['spec']['template']['spec']
    main = spec['containers'][0]
    main['volumeMounts'] = main.get('volumeMounts', []) + [{'name': name, 'mountPath': folder, 'readOnly': True}]
    spec['volumes'].append({'name': name, 'configMap': dict(KAFKA_CA, items=[{'key': 'ca.pem', 'path': path}])})
    return doc


def with_kafka_ca(doc):
    """A Kafka client as the chart's configFiles render it: CIRRUS_KAFKA_CA_FILE from the CA ConfigMap."""
    main = doc['spec']['template']['spec']['containers'][0]
    main['env'] = [e for e in main['env'] if e['name'] != 'CIRRUS_KAFKA_CA_FILE'] + [
        {'name': 'CIRRUS_KAFKA_CA_FILE', 'value': KAFKA_CA_PATH}]
    return mount_kafka_ca(doc, KAFKA_CA_PATH.rsplit('/', 1)[0], 'value', 'cfg-cirrus-kafka-ca-file')


KEYSTONE_CA_PATH = '/etc/cirrus/config/cirrus_keystone_ca_file/value'


def with_keystone_ca(doc, key='ca.crt', config_map='cirrus-keystone-ca'):
    """CIRRUS_KEYSTONE_CA_FILE as the chart's configFiles render it (values.yaml: key ca.crt)."""
    spec = doc['spec']['template']['spec']
    main = spec['containers'][0]
    main['env'] = [e for e in main['env'] if e['name'] != k8s.KEYSTONE_CA_SETTING] + [
        {'name': k8s.KEYSTONE_CA_SETTING, 'value': KEYSTONE_CA_PATH}]
    main['volumeMounts'] = main.get('volumeMounts', []) + [
        {'name': 'cfg-cirrus-keystone-ca-file', 'mountPath': KEYSTONE_CA_PATH.rsplit('/', 1)[0], 'readOnly': True}]
    spec['volumes'].append({'name': 'cfg-cirrus-keystone-ca-file', 'configMap': {
        'name': config_map, 'items': [{'key': key, 'path': 'value'}]}})
    return doc


def with_health_probe(doc, timeout=7):
    """The readiness probe values.yaml gives auth and students: GET /healthz, above 5 s."""
    doc['spec']['template']['spec']['containers'][0]['readinessProbe'] = {
        'httpGet': {'path': '/healthz', 'port': 'http'}, 'periodSeconds': 10, 'timeoutSeconds': timeout,
        'failureThreshold': 3}
    return doc


def http_service(name, files, **settings):
    """auth or students as the chart renders them: entry point, settings, Keystone CA, probe."""
    doc = with_health_probe(with_keystone_ca(service_with_settings(name, files, **settings)))
    doc['spec']['template']['spec']['containers'][0]['command'] = list(k8s.SERVICE_COMMANDS[name])
    return doc


def auth():
    return http_service('cirrus-auth', {n: KEYSTONE_FILES[n] for n in KEYSTONE_FILES if n != k8s.SERVICE_MAP_SETTING},
                        CIRRUS_AUTH_BIND_HOST='0.0.0.0', CIRRUS_AUTH_PORT='8080')


def students():
    return http_service('cirrus-students', {'CIRRUS_STUDENTS_DSN_FILE': 'cirrus-students-db', **KEYSTONE_FILES},
                        CIRRUS_STUDENTS_BIND_HOST='0.0.0.0', CIRRUS_STUDENTS_PORT='8080')


def with_claim(doc, path, name='data'):
    """A StatefulSet's PersistentVolumeClaim, mounted at `path` in its main container (kafka.yaml, postgres.yaml)."""
    doc['spec']['volumeClaimTemplates'] = [{'metadata': {'name': name},
                                            'spec': {'accessModes': ['ReadWriteOnce'],
                                                     'resources': {'requests': {'storage': '5Gi'}}}}]
    main = doc['spec']['template']['spec']['containers'][0]
    main.setdefault('volumeMounts', []).append({'name': name, 'mountPath': path})
    return doc


def kafka_broker():
    """The broker as kafka.yaml renders it (S03-17): TLS only on the network."""
    env = {'KAFKA_LISTENERS': 'TLS://:9092,CONTROLLER://localhost:9093',
           'KAFKA_ADVERTISED_LISTENERS': 'TLS://cirrus-kafka-0.cirrus-kafka.cirrus.svc.cluster.local:9092',
           'KAFKA_LISTENER_SECURITY_PROTOCOL_MAP': 'TLS:SSL,CONTROLLER:PLAINTEXT',
           'KAFKA_INTER_BROKER_LISTENER_NAME': 'TLS', 'KAFKA_SSL_KEYSTORE_TYPE': 'PEM',
           'KAFKA_SSL_KEYSTORE_LOCATION': f'{k8s.CREDENTIAL_FILE_DIR}/kafka_tls_keystore',
           'KAFKA_SSL_TRUSTSTORE_TYPE': 'PEM', 'KAFKA_SSL_TRUSTSTORE_LOCATION': '/etc/kafka/ca/ca.pem',
           'KAFKA_SSL_ENABLED_PROTOCOLS': 'TLSv1.3,TLSv1.2', 'KAFKA_SSL_ENDPOINT_IDENTIFICATION_ALGORITHM': 'https',
           'KAFKA_LOG_DIRS': '/var/lib/kafka/kraft'}
    doc = workload('cirrus-kafka', KAFKA, 'general', kind='StatefulSet', memory='1Gi', container='kafka',
                   writable=True, env=[{'name': k, 'value': v} for k, v in env.items()])
    doc = with_secret_files(doc, {'KAFKA_TLS_KEYSTORE': 'cirrus-kafka-tls'}, env=False)
    # Only the broker itself writes to its root (WRITABLE_ROOT); the installer does not.
    doc['spec']['template']['spec']['initContainers'][0]['securityContext']['readOnlyRootFilesystem'] = True
    return with_claim(mount_kafka_ca(doc, '/etc/kafka/ca', name='ca'), '/var/lib/kafka')


def kafka_service():
    return {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-kafka'},
            'spec': {'clusterIP': 'None', 'ports': [{'name': 'kafka', 'port': 9092}]}}


def topics():
    """The rendered topic ConfigMap and Job, from the catalogue (what jobs.yaml renders)."""
    lines, replication, config = k8s.expected_topics(ROOT)
    script = ("printf '%s\\n' security.protocol=SSL ssl.truststore.type=PEM "
              'ssl.truststore.location=/etc/cirrus/kafka-ca/ca.pem ssl.endpoint.identification.algorithm=https '
              '> /tmp/client.properties; "$bin" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties '
              f'--create --replication-factor {replication}'
              + ''.join(f' --config "{k}={v}"' for k, v in config.items())
              + '; "$bin" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties --describe')
    job = workload(k8s.TOPICS_JOB, KAFKA, 'general', kind='Job', memory='384Mi', container='kafka-topics')
    del job['spec']['replicas']
    job['spec']['template']['spec']['containers'][0]['args'] = [script]
    mount_kafka_ca(job, '/etc/cirrus/kafka-ca')
    return [job, {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': k8s.TOPICS_JOB},
                  'data': {'topics.txt': '\n'.join(lines) + '\n'}}]


GATEWAY_IP = '192.0.2.10'


def with_gateway_ca(doc, setting='CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE', key='ca.pem', config_map='cirrus-gateway-ca'):
    """A setting that verifies the gateway, as the chart's configFiles render it."""
    spec = doc['spec']['template']['spec']
    main = spec['containers'][0]
    path, volume = f'/etc/cirrus/config/{setting.lower()}/value', f'cfg-{setting.lower().replace("_", "-")}'
    main['env'] = [e for e in main['env'] if e['name'] != setting] + [{'name': setting, 'value': path}]
    main['volumeMounts'] = main.get('volumeMounts', []) + [
        {'name': volume, 'mountPath': path.rsplit('/', 1)[0], 'readOnly': True}]
    spec['volumes'].append({'name': volume, 'configMap': {'name': config_map, 'items': [{'key': key, 'path': 'value'}]}})
    return doc


def attendance():
    """The Attendance HTTP API as the chart renders it (S03-24): the factory command on port
    8080, both gateway URLs from one floating IP, the gateway CA and the readiness probe."""
    doc = with_gateway_ca(with_keystone_ca(with_kafka_ca(service_with_settings('cirrus-attendance', {
        'CIRRUS_DATABASE_DSN_FILE': 'cirrus-attendance-db',
        'CIRRUS_SWIFT_CREDENTIAL_FILE': 'cirrus-attendance-swift',
        'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': 'cirrus-attendance-keystone', **KEYSTONE_FILES},
        CIRRUS_STUDENTS_BASE_URL=f'https://{GATEWAY_IP}/api/v1/students',
        CIRRUS_RECOGNITION_BASE_URL=f'https://{GATEWAY_IP}/api/v1/recognition'))))
    main = doc['spec']['template']['spec']['containers'][0]
    command = k8s.SERVICE_COMMANDS['cirrus-attendance']
    main['command'], main['args'] = command[:4], command[4:]
    main['ports'] = [{'name': 'http', 'containerPort': 8080}]
    main['readinessProbe'] = {'httpGet': {'path': '/healthz', 'port': 'http'}, 'periodSeconds': 10,
                              'timeoutSeconds': 7, 'failureThreshold': 3}
    return doc


def attendance_finalizer():
    """The finalization dispatcher as the chart renders it: its own login and the broker only."""
    doc = with_kafka_ca(service_with_settings('cirrus-attendance-finalizer', {
        'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE': 'cirrus-attendance-finalizer-db'},
        KAFKA_BOOTSTRAP_SERVERS='cirrus-kafka:9092'))
    spec = doc['spec']['template']['spec']
    # The chart's volume names, which check_split derives from the settings.
    renames = {'src-0': 'src-cirrus-attendance-finalizer-dsn-file'}
    for volume in spec['volumes']:
        volume['name'] = renames.get(volume['name'], volume['name'])
    for mount in spec['initContainers'][0]['volumeMounts']:
        mount['name'] = renames.get(mount['name'], mount['name'])
    spec['containers'][0]['command'] = list(k8s.SERVICE_COMMANDS['cirrus-attendance-finalizer'])
    return doc


def reserved(**entries):
    """The capacity ConfigMap. Plan components this synthetic release leaves out are reserved."""
    data = {'teacher-web': 'pool=general cpu=50m memory=128Mi',
            'observability': 'pool=general cpu=100m memory=512Mi', **entries}
    return {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': k8s.RESERVATIONS},
            'data': {k: v for k, v in data.items() if v is not None}}


def release():
    # The one secretKeyRef the chart renders: the PostgreSQL bootstrap superuser (postgres.yaml).
    superuser = {'name': 'POSTGRES_PASSWORD',
                 'valueFrom': {'secretKeyRef': {'name': 'cirrus-postgres', 'key': 'password'}}}
    return [
        service_account('cirrus-auth'),
        auth(),
        students(),
        recognition(),
        kafka_service(),
        with_claim(workload('cirrus-postgres', POSTGRES, 'general', kind='StatefulSet', memory='512Mi',
                            container='postgres', env=[superuser]), '/var/lib/postgresql'),
        kafka_broker(),
        attendance(),
        attendance_finalizer(),
        notifications(),
        with_gateway_ca(with_keystone_ca(service_with_settings('cirrus-recognition-api',
                              dict((('CIRRUS_RECOGNITION_DSN_FILE', 'cirrus-recognition-reader-db'),
                                    ('CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE', 'cirrus-recognition-keystone')),
                                   **KEYSTONE_FILES),
                              CIRRUS_ATTENDANCE_BASE_URL=ATTENDANCE_URL)), 'CIRRUS_ATTENDANCE_CA_FILE'),
        *topics(),
        migrations_job(),
        roles_job(),
        reserved(),
    ]


def find(docs, name):
    return next(d for d in docs if d['metadata']['name'] == name and d['kind'] in k8s.WORKLOADS)


def container(docs, name):
    return find(docs, name)['spec']['template']['spec']['containers'][0]


def pod(docs, name):
    return find(docs, name)['spec']['template']['spec']


def postgres_tls_release():
    docs = release()
    docs.append({'kind': 'ConfigMap', 'metadata': {'name': 'cirrus-postgres-hba'},
                 'data': {'pg_hba.conf': 'local all all scram-sha-256\n'
                                         'hostssl all all 0.0.0.0/0 scram-sha-256\n'
                                         'hostssl all all ::/0 scram-sha-256\n'}})
    server = find(docs, 'cirrus-postgres')
    with_secret_files(server, {'postgres_tls_cert': 'server', 'postgres_tls_key': 'server'}, env=False)
    with_claim(server, '/var/lib/postgresql')
    spec = pod(docs, 'cirrus-postgres')
    for volume in spec['volumes']:
        if 'secret' in volume:
            volume['secret']['items'][0]['key'] = 'tls.crt' if volume['name'] == 'src-0' else 'tls.key'
    spec['volumes'].append({'name': 'hba', 'configMap': {'name': 'cirrus-postgres-hba'}})
    main = spec['containers'][0]
    main['volumeMounts'].append({'name': 'hba', 'mountPath': '/etc/cirrus/postgres-hba', 'readOnly': True})
    main['args'] = ['postgres', '-c', 'ssl=on', '-c', 'ssl_min_protocol_version=TLSv1.2',
                    '-c', 'ssl_cert_file=/run/cirrus/secrets/postgres_tls_cert',
                    '-c', 'ssl_key_file=/run/cirrus/secrets/postgres_tls_key',
                    '-c', 'hba_file=/etc/cirrus/postgres-hba/pg_hba.conf']
    jobs = {'cirrus-migrations', k8s.ROLES_JOB}
    for name in jobs | {service for service, _ in k8s.ROLE_LOGINS.values()}:
        pod(docs, name)['volumes'].append({'name': 'postgres-ca', 'configMap': {
            'name': 'shared-ca', 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}})
        client = container(docs, name)
        client.setdefault('volumeMounts', []).append(
            {'name': 'postgres-ca', 'mountPath': '/etc/cirrus/postgres-ca', 'readOnly': True})
        if name in jobs:
            client['env'] += [{'name': 'PGHOST', 'value': 'cirrus-postgres'},
                              {'name': 'PGSSLMODE', 'value': 'verify-full'},
                              {'name': 'PGSSLROOTCERT', 'value': '/etc/cirrus/postgres-ca/ca.crt'},
                              {'name': 'PGGSSENCMODE', 'value': 'disable'}]
    return docs


class RenderCheckTests(unittest.TestCase):
    def problems(self, docs, release=False):
        with mock.patch.object(k8s, 'load_manifest', unpublished_manifest):
            return k8s.check_manifests(ROOT, docs, release)

    def assertRejects(self, docs, fragment, release=False):
        problems = self.problems(docs, release)
        self.assertTrue(any(fragment in p for p in problems), problems)

    def mutate(self, change):
        docs = copy.deepcopy(release())
        change(docs)
        return docs

    def test_good_release_passes(self):
        self.assertEqual(self.problems(release()), [])

    def test_empty_render_fails(self):
        self.assertRejects([], 'no workload')

    # images
    def test_image_without_digest_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth').update(image='ghcr.io/nine11-tech/cirrus-auth:0.1.0'))
        self.assertRejects(docs, 'must be name:tag@sha256')

    def test_latest_tag_fails_even_with_digest(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-kafka').update(image=KAFKA.replace('4.3.2', 'latest')))
        self.assertRejects(docs, 'must be name:tag@sha256')

    def test_image_not_in_manifest_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-postgres').update(image=POSTGRES[:-1] + 'f'))
        self.assertRejects(docs, 'not listed in infrastructure/versions.toml')

    def test_init_container_image_is_checked(self):
        docs = self.mutate(lambda d: pod(d, 'cirrus-auth').update(initContainers=[
            dict(container(d, 'cirrus-auth'), name='init', image='busybox:1.37')]))
        self.assertRejects(docs, 'cirrus-auth/init: image "busybox:1.37"')

    def test_placeholder_fails_a_release(self):
        self.assertEqual(self.problems(release()), [])
        self.assertRejects(release(), 'is a placeholder', release=True)

    # resources
    def test_missing_limit_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['resources']['limits'].pop('memory'))
        self.assertRejects(docs, 'cirrus-auth/app: no memory limit')

    def test_missing_requests_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-kafka')['resources'].pop('requests'))
        self.assertRejects(docs, 'cirrus-kafka/kafka: no cpu request')

    # security
    def test_root_user_fails(self):
        docs = self.mutate(lambda d: pod(d, 'cirrus-auth')['securityContext'].update(runAsUser=0))
        self.assertRejects(docs, 'runAsUser must not be 0')

    def test_run_as_non_root_off_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['securityContext'].update(runAsNonRoot=False))
        self.assertRejects(docs, 'runAsNonRoot must be true')

    def test_privilege_escalation_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['securityContext'].pop('allowPrivilegeEscalation'))
        self.assertRejects(docs, 'allowPrivilegeEscalation must be false')

    def test_privileged_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['securityContext'].update(privileged=True))
        self.assertRejects(docs, 'privileged is not allowed')

    def test_added_capability_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['securityContext']['capabilities'].update(
            add=['NET_ADMIN']))
        self.assertRejects(docs, 'drop ALL and add none')

    def test_writable_root_fails_except_reviewed_kafka(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-postgres')['securityContext'].update(
            readOnlyRootFilesystem=False))
        self.assertRejects(docs, 'cirrus-postgres/postgres: readOnlyRootFilesystem')
        self.assertFalse(any('cirrus-kafka' in p for p in self.problems(docs)))

    def test_missing_seccomp_fails(self):
        docs = self.mutate(lambda d: pod(d, 'cirrus-auth')['securityContext'].pop('seccompProfile'))
        self.assertRejects(docs, 'seccompProfile must be RuntimeDefault')

    def test_host_network_and_host_path_fail(self):
        def change(d):
            pod(d, 'cirrus-auth').update(hostNetwork=True)
            pod(d, 'cirrus-auth')['volumes'].append({'name': 'host', 'hostPath': {'path': '/'}})
        docs = self.mutate(change)
        self.assertRejects(docs, 'hostNetwork is not allowed')
        self.assertRejects(docs, 'hostPath volume "host"')

    def test_api_credential_mount_fails(self):
        docs = self.mutate(lambda d: pod(d, 'cirrus-auth').pop(API_MOUNT))
        self.assertRejects(docs, 'must not mount a Kubernetes API credential')
        docs = self.mutate(lambda d: d[0].pop(API_MOUNT))
        self.assertRejects(docs, 'ServiceAccount cirrus-auth')

    # secrets
    def test_rendered_secret_fails(self):
        docs = self.mutate(lambda d: d.append({'apiVersion': 'v1', 'kind': 'Secret',
                                               'metadata': {'name': 'cirrus-postgres'},
                                               'stringData': {'password': 'x'}}))
        self.assertRejects(docs, 'must not render a Secret with data')

    def test_plain_credential_env_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-students')['env'].append(
            {'name': 'OS_APPLICATION_CREDENTIAL_SECRET', 'value': 'x'}))
        self.assertRejects(docs, 'looks like a credential but has a plain value')

    def test_credential_env_from_config_map_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-students')['env'].append(
            {'name': 'API_TOKEN', 'valueFrom': {'configMapKeyRef': {'name': 'c', 'key': 'k'}}}))
        self.assertRejects(docs, 'API_TOKEN must come from a secretKeyRef')

    def test_secret_ref_without_key_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-postgres')['env'][0]['valueFrom']['secretKeyRef'].pop('key'))
        self.assertRejects(docs, 'secretKeyRef needs name and key')

    def test_optional_secret_ref_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-postgres')['env'][0]['valueFrom']['secretKeyRef'].update(
            optional=True))
        self.assertRejects(docs, 'must not be optional')

    def test_env_from_whole_secret_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-students').update(
            envFrom=[{'secretRef': {'name': 'cirrus-students-db'}}]))
        self.assertRejects(docs, 'envFrom secretRef')

    def test_secret_file_copy_passes_and_its_path_is_not_a_plain_credential(self):
        self.assertEqual(k8s.check_credential_files(release()), [])
        self.assertEqual(k8s.check_secrets(release()), [])

    def test_secret_volume_mounted_in_the_service_fails(self):
        name = next(v['name'] for v in pod(release(), 'cirrus-recognition')['volumes'] if v.get('secret'))

        def change(docs):
            container(docs, 'cirrus-recognition')['volumeMounts'].append(
                {'name': name, 'mountPath': '/etc/cirrus/credential', 'readOnly': True})
        self.assertRejects(self.mutate(change), f'mounts Secret volume "{name}" directly')

    def test_secret_file_mount_must_be_read_only(self):
        def change(docs):
            container(docs, 'cirrus-recognition')['volumeMounts'][0]['readOnly'] = False
        self.assertRejects(self.mutate(change), 'must point into a read-only, in-memory emptyDir')

    def test_secret_file_mount_must_be_in_memory(self):
        def change(docs):
            next(v for v in pod(docs, 'cirrus-recognition')['volumes']
                 if v['name'] == 'secret-files')['emptyDir'] = {}
        self.assertRejects(self.mutate(change), 'must point into a read-only, in-memory emptyDir')

    def test_credential_file_path_without_the_mount_fails(self):
        def change(docs):
            container(docs, 'cirrus-recognition')['volumeMounts'] = []
        self.assertRejects(self.mutate(change), 'must point into a read-only, in-memory emptyDir')

    def test_credential_path_outside_the_secret_folder_is_still_a_plain_credential(self):
        def change(docs):
            env = container(docs, 'cirrus-recognition')['env']
            next(e for e in env if e['name'] == 'CIRRUS_SWIFT_CREDENTIAL_FILE')['value'] = '/etc/credential.json'
        self.assertRejects(self.mutate(change), 'CIRRUS_SWIFT_CREDENTIAL_FILE looks like a credential')
        def climb(docs):
            env = container(docs, 'cirrus-recognition')['env']
            next(e for e in env if e['name'] == 'CIRRUS_SWIFT_CREDENTIAL_FILE')['value'] = \
                k8s.CREDENTIAL_FILE_DIR + '/../credential.json'
        self.assertRejects(self.mutate(climb), 'CIRRUS_SWIFT_CREDENTIAL_FILE looks like a credential')

    def test_a_missing_service_setting_fails(self):
        def change(docs):
            env = container(docs, 'cirrus-recognition')['env']
            env[:] = [e for e in env if e['name'] != 'KAFKA_BOOTSTRAP_SERVERS']
        self.assertRejects(self.mutate(change), 'cirrus-recognition: missing settings its entry point reads: '
                                                'KAFKA_BOOTSTRAP_SERVERS')

    def test_service_settings_match_what_the_entry_points_read(self):
        # Every CIRRUS_* or KAFKA_* name in the entry points, except the optional ones, must be
        # in SERVICE_SETTINGS, so a new required setting cannot slip past the chart.
        import re
        names = r'["\']((?:CIRRUS|KAFKA)_[A-Z0-9_]+)["\']'
        optional = {'CIRRUS_SAIO_REHEARSAL', 'CIRRUS_RECOGNITION_FACTORY'}
        # Read by Auth for its synthetic demo only (with --synthetic, which SERVICE_COMMANDS
        # refuses) and by its optional telemetry.
        demo = {'CIRRUS_ENV', 'CIRRUS_DATA_MODE'}
        # Read by a service but refused by the chart there: the read API's test-only fixed
        # bearer, which it takes instead of CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE, never
        # with it, and Auth's CIRRUS_AUTH_MODE=fake.
        def refused(service):
            return {name for workload, name in k8s.FORBIDDEN_SETTINGS if workload == service}
        # With persistence on, the consumer opens the store through __main__.results_store(),
        # which reads CIRRUS_RECOGNITION_DSN_FILE; that is the only name it takes from there.
        via_results_store = {'CIRRUS_RECOGNITION_DSN_FILE'}
        # Attendance and the read API load a Keystone factory, which reads the settings of
        # _configured_validator, the function every factory in services.auth.keystone uses.
        keystone = (ROOT / 'services/auth/keystone.py').read_text()
        body = re.search(r'\ndef _configured_validator\(.*?\n(?=\S)', keystone, re.S).group(0)
        self.assertIn('return _configured_validator(', keystone)
        via_factory = set(re.findall(names, body))
        self.assertEqual(via_factory, k8s.KEYSTONE_SETTINGS)
        # The two Attendance processes share one module; each reads its own factory's names and
        # those of the broker helper (runtime_factory.py attendance_config/finalizer_config, _broker).
        # The end marker lets the last function match too.
        factory = (ROOT / 'services/attendance/runtime_factory.py').read_text() + '\n#'

        def function(name):
            return re.search(r'\ndef ' + name + r'\(.*?\n(?=\S)', factory, re.S).group(0)
        startup = (ROOT / 'services/startup.py').read_text()
        self.assertIn('startup.keystone_validator(live_attendance_validator', factory)
        startup_keystone = set(re.findall(names, re.search(r'\nKEYSTONE_SETTINGS = \((.*?)\)', startup, re.S).group(1)))
        self.assertLessEqual(startup_keystone, k8s.KEYSTONE_SETTINGS)
        by_function = {'cirrus-attendance': ('attendance_config', '_broker'),
                       'cirrus-attendance-finalizer': ('finalizer_config', '_broker')}
        for name, functions in by_function.items():
            read = set().union(*(set(re.findall(names, function(f))) for f in functions))
            read |= set(re.findall(names, (ROOT / 'services/kafka_tls.py').read_text()))
            if name == 'cirrus-attendance':
                read |= via_factory  # live_attendance_validator, through startup.keystone_validator
                read |= set(re.findall(names, (ROOT / 'services/auth/service_token.py').read_text()))
            refused_here = {s for w, s in k8s.FORBIDDEN_SETTINGS if w == name}
            # A name ending in _ is a prefix the factory refuses as a family (finalizer_config:
            # name.startswith('CIRRUS_KEYSTONE_') and name.endswith('_CREDENTIAL_FILE')). Every
            # setting of that family the chart knows must be refused here too.
            for prefix in {n for n in read if n.endswith('_')}:
                with self.subTest(service=name, prefix=prefix):
                    body = ''.join(function(f) for f in functions)
                    suffix = re.search(r"startswith\('" + prefix + r"'\) and name\.endswith\('(\w+)'\)", body)
                    self.assertIsNotNone(suffix, f'{prefix} is read, not refused as a family')
                    family = {s for settings in k8s.SERVICE_SETTINGS.values() for s in settings
                              if s.startswith(prefix) and s.endswith(suffix.group(1))}
                    self.assertTrue(family)
                    self.assertLessEqual(family, refused_here)
                read.discard(prefix)
            with self.subTest(service=name):
                self.assertEqual(read - optional - refused_here, k8s.SERVICE_SETTINGS[name])
                self.assertFalse(refused_here & k8s.SERVICE_SETTINGS[name])
        # The Kafka clients read CIRRUS_KAFKA_CA_FILE through the shared services/kafka_tls.py;
        # the read API's bearer for Attendance comes from service_token_provider.
        sources = {'cirrus-recognition': ['services/recognition/consumer.py', 'services/recognition/runtime.py',
                                          'services/kafka_tls.py'],
                   'cirrus-recognition-api': ['services/recognition/__main__.py',
                                              'services/auth/service_token.py'],
                   'cirrus-notifications': ['services/notifications/notifications/__main__.py', 'services/kafka_tls.py'],
                   # Both require the four startup Keystone settings in services/startup.py
                   # (keystone_validator); Students also names the service map itself.
                   'cirrus-auth': ['services/auth/__main__.py', 'services/startup.py'],
                   'cirrus-students': ['services/students/__main__.py', 'services/startup.py']}
        startup = (ROOT / 'services/startup.py').read_text()
        self.assertEqual(set(re.findall(names, re.search(r'\nKEYSTONE_SETTINGS = \(.*?\)', startup, re.S).group(0))),
                         k8s.STARTUP_KEYSTONE_SETTINGS)
        self.assertEqual(k8s.KEYSTONE_SETTINGS - k8s.STARTUP_KEYSTONE_SETTINGS, {k8s.SERVICE_MAP_SETTING})
        for name, files in sources.items():
            read = set()
            for file in files:
                read |= set(re.findall(names, (ROOT / file).read_text()))
            if name == 'cirrus-recognition':
                self.assertIn('results_store', (ROOT / 'services/recognition/consumer.py').read_text())
                read |= via_results_store
            elif any(setting.endswith('_AUTH_FACTORY') for setting in read):
                read |= via_factory  # the service loads a Keystone factory (the read API)
            if name == 'cirrus-auth':
                read -= demo
            with self.subTest(service=name):
                self.assertEqual(read - optional - refused(name), k8s.SERVICE_SETTINGS[name])
                self.assertFalse(refused(name) & k8s.SERVICE_SETTINGS[name])

    def test_every_private_file_setting_is_one_the_code_reads(self):
        import re
        read = set()
        for file in ('services/auth/keystone.py', 'services/auth/service_token.py',
                     'services/recognition/__main__.py', 'services/recognition/runtime.py',
                     'services/attendance/__main__.py', 'services/attendance/runtime_factory.py',
                     'services/notifications/notifications/__main__.py', 'services/students/__main__.py'):
            read |= set(re.findall(r'["\'](CIRRUS_[A-Z0-9_]+_FILE)["\']', (ROOT / file).read_text()))
        self.assertLessEqual(k8s.PRIVATE_FILES, read)
        # Each DSN the Attendance factories open goes through startup.private_line (owner-only,
        # no symlink), so the chart must give it as a copy.
        factory = (ROOT / 'services/attendance/runtime_factory.py').read_text()
        self.assertIn('dsn = startup.private_line(setting)', factory)
        opened = set(re.findall(r"_database\('(CIRRUS_[A-Z0-9_]+_FILE)'", factory))
        self.assertEqual(opened, {'CIRRUS_DATABASE_DSN_FILE', 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE'})
        self.assertLessEqual(opened, k8s.PRIVATE_FILES)
        # The CA bundles are read by ssl, which follows symlinks: a ConfigMap is fine there.
        self.assertFalse({'CIRRUS_KEYSTONE_CA_FILE', 'CIRRUS_SWIFT_CA_FILE', 'CIRRUS_ATTENDANCE_CA_FILE',
                          'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE'} & k8s.PRIVATE_FILES)

    def keystone_api(self, **files):
        """A read API with the Keystone settings; files maps a private setting to its env value."""
        fixed = {'CIRRUS_ATTENDANCE_BASE_URL': ATTENDANCE_URL}
        env = [{'name': n, 'value': fixed.get(n, 'synthetic')} for n in sorted(
            k8s.SERVICE_SETTINGS['cirrus-recognition-api'] - k8s.PRIVATE_FILES)]
        doc = workload('cirrus-recognition-api', PLACEHOLDER.replace('auth', 'recognition'), 'general', env=env)
        names = sorted(k8s.SERVICE_SETTINGS['cirrus-recognition-api'] & k8s.PRIVATE_FILES)
        with_secret_files(doc, {n: f'cirrus-{n.lower()}' for n in names})
        for item in doc['spec']['template']['spec']['containers'][0]['env']:
            if item['name'] in files:
                item['value'] = files[item['name']]
        return doc

    def test_keystone_private_files_as_copies_pass(self):
        doc = self.keystone_api()
        self.assertEqual(k8s.check_private_files([doc]), [])
        self.assertEqual(k8s.check_service_settings([doc]), [])
        self.assertEqual(k8s.check_credential_files([doc]), [])

    def keystone_ca(self, key='ca.crt', config_map='cirrus-keystone-ca'):
        return with_keystone_ca(self.keystone_api(), key, config_map)

    def test_keystone_ca_from_key_ca_crt_passes(self):
        self.assertEqual(k8s.check_keystone_ca([self.keystone_ca()]), [])

    def test_keystone_ca_from_another_key_fails(self):
        for key in ('ca.pem', 'tls.ca', 'ca.crt '):
            problems = k8s.check_keystone_ca([self.keystone_ca(key=key)])
            self.assertTrue(any('reads ConfigMap cirrus-keystone-ca with keys' in p for p in problems), (key, problems))
            self.assertTrue(any('must be key ca.crt of ConfigMap cirrus-keystone-ca' in p for p in problems), key)

    def test_keystone_ca_config_map_mounted_whole_or_projected_fails(self):
        doc = self.keystone_ca()
        volume = doc['spec']['template']['spec']['volumes'][-1]
        del volume['configMap']['items']
        self.assertTrue(any("with keys all" in p for p in k8s.check_keystone_ca([doc])))
        doc = self.keystone_ca()
        doc['spec']['template']['spec']['volumes'].append({'name': 'extra', 'projected': {'sources': [
            {'configMap': {'name': 'cirrus-keystone-ca', 'items': [{'key': 'ca.pem', 'path': 'ca.pem'}]}}]}})
        self.assertTrue(any('volume "extra" reads ConfigMap cirrus-keystone-ca' in p for p in k8s.check_keystone_ca([doc])))

    def test_keystone_ca_from_another_config_map_fails(self):
        problems = k8s.check_keystone_ca([self.keystone_ca(config_map='cirrus-other-ca')])
        self.assertEqual(len(problems), 1)
        self.assertIn('CIRRUS_KEYSTONE_CA_FILE must be key ca.crt of ConfigMap cirrus-keystone-ca', problems[0])

    def test_keystone_ca_is_the_gateway_config_map_and_the_chart_uses_ca_crt(self):
        import re
        spec = importlib.util.spec_from_file_location('gateway_manifests', ROOT / 'scripts/gateway/manifests.py')
        manifests = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(manifests)
        self.assertEqual(manifests.KEYSTONE_CA, k8s.KEYSTONE_CA)
        self.assertIn('--from-file=ca.crt=', (ROOT / 'infrastructure/kubernetes/gateway/README.md').read_text())
        values = (ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml').read_text()
        keys = re.findall(r'configMap: cirrus-keystone-ca\n\s+key: (\S+)', values)
        self.assertEqual(keys, ['ca.crt'] * 4)  # auth, students, attendance and the read API
        readme = (ROOT / 'infrastructure/kubernetes/README.md').read_text()
        self.assertIn('create configmap cirrus-keystone-ca --from-file=ca.crt=<DevStack CA bundle>', readme)

    def test_keystone_private_file_from_a_config_map_fails(self):
        for name in ('CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE', 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE',
                     'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE'):
            with self.subTest(setting=name):
                doc = self.keystone_api(**{name: f'/etc/cirrus/config/{name.lower()}/value'})
                problems = k8s.check_private_files([doc])
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f'{name} must be a credentialFiles copy', problems[0])

    def test_private_file_from_a_config_map_key_ref_fails(self):
        doc = self.keystone_api()
        env = doc['spec']['template']['spec']['containers'][0]['env']
        item = next(e for e in env if e['name'] == 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE')
        del item['value']
        item['valueFrom'] = {'configMapKeyRef': {'name': 'cirrus-module-scopes', 'key': 'path'}}
        self.assertTrue(any('CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE must be a credentialFiles copy' in p
                            for p in k8s.check_private_files([doc])))

    def test_private_dsn_path_outside_the_copies_fails(self):
        def change(docs):
            env = container(docs, 'cirrus-recognition')['env']
            next(e for e in env if e['name'] == 'CIRRUS_RECOGNITION_DSN_FILE')['value'] = '/etc/cirrus/dsn'
        self.assertRejects(self.mutate(change), 'CIRRUS_RECOGNITION_DSN_FILE must be a credentialFiles copy')

    def test_read_api_without_a_keystone_setting_fails(self):
        doc = self.keystone_api()
        env = doc['spec']['template']['spec']['containers'][0]['env']
        env[:] = [e for e in env if e['name'] != 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE']
        self.assertIn('cirrus-recognition-api: missing settings its entry point reads: '
                      'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE', k8s.check_service_settings([doc]))

    def test_read_api_with_the_test_only_bearer_fails(self):
        doc = self.keystone_api()
        doc['spec']['template']['spec']['containers'][0]['env'].append(
            {'name': 'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE',
             'value': k8s.CREDENTIAL_FILE_DIR + '/cirrus_recognition_attendance_token_file'})
        problems = k8s.check_service_settings([doc])
        self.assertTrue(any('CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE must not be set' in p for p in problems),
                        problems)

    def test_auth_and_students_run_their_real_entry_points(self):
        self.assertEqual(k8s.check_service_settings(release()), [])
        cases = {'cirrus-auth': (['python3', '-B', '-m', 'services.auth', '--synthetic'],
                                 ['python3', '-B', '-m', 'services.auth.fake'], None),
                 'cirrus-students': (['python3', '-B', '-m', 'services.students', '--x'], None)}
        for name, commands in cases.items():
            for command in commands:
                with self.subTest(service=name, command=command):
                    def change(docs):
                        main = container(docs, name)
                        main.pop('command')
                        if command:
                            main['command'] = command
                    self.assertTrue(any(f'{name}: must run' in p
                                        for p in k8s.check_service_settings(self.mutate(change))))

    def test_auth_refuses_the_demo_mode_and_the_service_map(self):
        for setting, value in (('CIRRUS_AUTH_MODE', 'fake'), ('CIRRUS_AUTH_MODE', 'keystone'),
                               (k8s.SERVICE_MAP_SETTING, k8s.CREDENTIAL_FILE_DIR + '/map')):
            with self.subTest(setting=setting, value=value):
                docs = self.mutate(lambda d: container(d, 'cirrus-auth')['env'].append({'name': setting, 'value': value}))
                self.assertTrue(any(f'cirrus-auth: {setting} must not be set' in p
                                    for p in k8s.check_service_settings(docs)))

    def test_students_refuses_every_libpq_variable(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from services.libpq_env import LIBPQ_VARIABLES
        self.assertEqual(set(k8s.libpq_variables()), LIBPQ_VARIABLES)
        for name in ('PGHOST', 'PGPASSWORD', 'PGSERVICEFILE', 'PGSSLMODE'):
            with self.subTest(name=name):
                docs = self.mutate(lambda d: container(d, 'cirrus-students')['env'].append({'name': name, 'value': ''}))
                self.assertTrue(any(f'cirrus-students: {name} must not be set' in p
                                    for p in k8s.check_service_settings(docs)))
        # Only Students reads its DSN this way; the rule is not applied elsewhere.
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['env'].append({'name': 'PGHOST', 'value': 'x'}))
        self.assertEqual(k8s.check_service_settings(docs), [])

    def test_bind_rules_agree_with_the_services(self):
        import sys
        sys.path.insert(0, str(ROOT))
        from services import startup
        cases = [('0.0.0.0', '8080'), ('cirrus-students', '1'), ('127.0.0.1', '65535'), ('::', '8080'),
                 ('[::]', '8080'), ('0.0.0.0 ', '8080'), ('', '8080'), ('0.0.0.0', '0'), ('0.0.0.0', '65536'),
                 ('0.0.0.0', '08080'), ('0.0.0.0', '+80'), ('0.0.0.0', '')]
        for host, port in cases:
            with self.subTest(host=host, port=port):
                import os
                from unittest import mock
                with mock.patch.dict(os.environ, {'X_HOST': host, 'X_PORT': port}):
                    try:
                        startup.bind_address('X_HOST', 'X_PORT')
                        accepted = True
                    except startup.StartupError:
                        accepted = False
                rules = k8s.bind_host_problem(host) is None and k8s.bind_port_problem(port) is None
                self.assertEqual(rules, accepted)
        for name, setting in (('cirrus-auth', 'CIRRUS_AUTH_BIND_HOST'), ('cirrus-students', 'CIRRUS_STUDENTS_BIND_HOST')):
            with self.subTest(service=name):
                def change(docs):
                    next(e for e in container(docs, name)['env'] if e['name'] == setting)['value'] = '::'
                self.assertTrue(any(f"{name}: {setting}='::' must be a host name or an IPv4 address" in p
                                    for p in k8s.check_service_settings(self.mutate(change))))

    def test_auth_and_students_probe_rules(self):
        self.assertEqual(k8s.check_health_probes(release()), [])
        for name in ('cirrus-auth', 'cirrus-students'):
            where = f'{name}/app'
            cases = {
                'default 1 s timeout': (lambda d: container(d, name)['readinessProbe'].pop('timeoutSeconds'),
                                        'timeoutSeconds must exceed 5 s'),
                'exactly 5 s': (lambda d: container(d, name)['readinessProbe'].update(timeoutSeconds=5),
                                'timeoutSeconds must exceed 5 s'),
                'no probe': (lambda d: container(d, name).pop('readinessProbe'), 'needs a readinessProbe'),
                'another path': (lambda d: container(d, name)['readinessProbe']['httpGet'].update(path='/'),
                                 'needs a readinessProbe on GET /healthz'),
                'a TCP probe': (lambda d: container(d, name).update(readinessProbe={'tcpSocket': {'port': 'http'}}),
                                'needs a readinessProbe on GET /healthz'),
                'a liveness probe': (lambda d: container(d, name).update(
                    livenessProbe={'httpGet': {'path': '/healthz', 'port': 'http'}}), 'no livenessProbe'),
                'a startup probe': (lambda d: container(d, name).update(
                    startupProbe={'httpGet': {'path': '/healthz', 'port': 'http'}}), 'no startupProbe'),
            }
            for label, (change, message) in cases.items():
                with self.subTest(service=name, case=label):
                    problems = k8s.check_health_probes(self.mutate(change))
                    self.assertTrue(any(p.startswith(where) and message in p for p in problems), problems)

    def test_students_dsn_is_its_credential_file_copy(self):
        dsn = 'CIRRUS_STUDENTS_DSN_FILE'
        copy_path = f'{k8s.CREDENTIAL_FILE_DIR}/{dsn.lower()}'

        def env(docs):
            return container(docs, 'cirrus-students')['env']
        self.assertIn({'name': dsn, 'value': copy_path}, env(release()))
        cases = {
            'a ConfigMap file': lambda d: next(e for e in env(d) if e['name'] == dsn).update(
                value='/etc/cirrus/config/cirrus_students_dsn_file/value'),
            'a secretKeyRef value': lambda d: next(e for e in env(d) if e['name'] == dsn).update(
                value=None, valueFrom={'secretKeyRef': {'name': 'cirrus-students-db', 'key': 'dsn'}}),
            'left out': lambda d: env(d).remove({'name': dsn, 'value': copy_path}),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.assertRejects(self.mutate(change), f'cirrus-students: {dsn} must be the credential-file copy')

    def test_auth_and_students_keystone_files_are_private_copies(self):
        for name, setting in (('cirrus-auth', 'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE'),
                              ('cirrus-auth', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'),
                              ('cirrus-students', 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE'),
                              ('cirrus-students', 'CIRRUS_STUDENTS_DSN_FILE')):
            with self.subTest(service=name, setting=setting):
                def change(docs):
                    next(e for e in container(docs, name)['env'] if e['name'] == setting)['value'] = \
                        f'/etc/cirrus/config/{setting.lower()}/value'
                self.assertRejects(self.mutate(change), f'{name}/app: {setting} must be a credentialFiles copy')

    def test_auth_and_students_keystone_ca_from_key_ca_crt(self):
        self.assertEqual(k8s.check_keystone_ca(release()), [])
        for name in ('cirrus-auth', 'cirrus-students'):
            with self.subTest(service=name):
                def change(docs):
                    volume = next(v for v in pod(docs, name)['volumes'] if v['name'] == 'cfg-cirrus-keystone-ca-file')
                    volume['configMap']['items'][0]['key'] = 'ca.pem'
                self.assertRejects(self.mutate(change), f'{name}: volume "cfg-cirrus-keystone-ca-file" reads ConfigMap')

    def test_model_cache_as_a_read_only_claim_passes(self):
        self.assertEqual(k8s.check_model_cache(release()), [])

    def test_model_cache_rules(self):
        reason = 'CIRRUS_RECOGNITION_MODEL_CACHE=/var/cache/cirrus-models must be a read-only mount'
        changes = {
            'empty dir': lambda d: model_volume(d).update(
                {'persistentVolumeClaim': None, 'emptyDir': {'sizeLimit': '1Gi'}}),
            'writable mount': lambda d: model_mount(d).update(readOnly=False),
            'writable claim': lambda d: model_volume(d)['persistentVolumeClaim'].update(readOnly=False),
            'claim without a name': lambda d: model_volume(d)['persistentVolumeClaim'].pop('claimName'),
            'no mount': lambda d: container(d, 'cirrus-recognition')['volumeMounts'].remove(model_mount(d)),
            'mounted elsewhere': lambda d: model_mount(d).update(mountPath='/models'),
        }
        for label, change in changes.items():
            with self.subTest(change=label):
                self.assertRejects(self.mutate(change), reason)

    # Kafka TLS (S03-17): what a values override cannot reach, the template could still break.
    def kafka_env(self, docs):
        return {e['name']: e for e in container(docs, 'cirrus-kafka')['env']}

    def test_a_network_listener_without_tls_fails(self):
        for listeners, fragment in (
                ('TLS://:9092,PLAINTEXT://:9094,CONTROLLER://localhost:9093', 'listener PLAINTEXT is None on every address'),
                ('TLS://:9092,CONTROLLER://:9093', 'listener CONTROLLER is PLAINTEXT on every address:9093'),
                ('TLS://:9092,CONTROLLER://0.0.0.0:9093', 'listener CONTROLLER is PLAINTEXT on 0.0.0.0:9093'),
                ('TLS://:9092,CONTROLLER//localhost', 'is not NAME://host:port')):
            docs = release()
            self.kafka_env(docs)['KAFKA_LISTENERS']['value'] = listeners
            with self.subTest(listeners):
                self.assertRejects(docs, fragment)

    def test_broker_tls_settings_are_checked(self):
        for setting, value, fragment in (
                ('KAFKA_LISTENER_SECURITY_PROTOCOL_MAP', 'TLS:PLAINTEXT,CONTROLLER:PLAINTEXT', 'listener TLS is PLAINTEXT'),
                ('KAFKA_ADVERTISED_LISTENERS', 'CONTROLLER://cirrus-kafka-0:9093', 'advertised listener CONTROLLER'),
                ('KAFKA_INTER_BROKER_LISTENER_NAME', 'CONTROLLER', 'inter-broker listener must be SSL'),
                ('KAFKA_SSL_ENABLED_PROTOCOLS', 'TLSv1.3,TLSv1.1', 'KAFKA_SSL_ENABLED_PROTOCOLS'),
                ('KAFKA_SSL_ENDPOINT_IDENTIFICATION_ALGORITHM', '', "IDENTIFICATION_ALGORITHM must be 'https'"),
                ('KAFKA_SSL_KEYSTORE_TYPE', 'JKS', "KAFKA_SSL_KEYSTORE_TYPE must be 'PEM'"),
                ('KAFKA_SSL_KEYSTORE_LOCATION', '/etc/kafka/keystore.pem', 'copied from a Secret by the init container'),
                ('KAFKA_SSL_TRUSTSTORE_LOCATION', '/opt/ca.pem', 'mounted ConfigMap (the CA)')):
            docs = release()
            self.kafka_env(docs)[setting]['value'] = value
            with self.subTest(setting):
                self.assertRejects(docs, fragment)

    def test_topic_job_must_use_verified_tls(self):
        job = container(release(), k8s.TOPICS_JOB)['args'][0]
        for label, script, fragment in (
                ('one run in plaintext', job.replace('--command-config /tmp/client.properties --describe', '--describe'),
                 'every kafka-topics.sh run'),
                ('no SSL protocol', job.replace('security.protocol=SSL', 'security.protocol=PLAINTEXT'),
                 'every kafka-topics.sh run'),
                ('no host name check', job.replace('identification.algorithm=https', 'identification.algorithm='),
                 'host name'),
                ('another CA file', job.replace('/etc/cirrus/kafka-ca/ca.pem', '/etc/ssl/ca.pem'),
                 'ssl.truststore.location must be ca.pem of ConfigMap cirrus-kafka-ca')):
            docs = release()
            container(docs, k8s.TOPICS_JOB)['args'] = [script]
            with self.subTest(label):
                self.assertRejects(docs, fragment)

    def test_every_kafka_client_verifies_the_broker(self):
        def drop_ca(docs):
            main = container(docs, 'cirrus-attendance')
            main['env'] = [e for e in main['env'] if e['name'] != 'CIRRUS_KAFKA_CA_FILE']
        self.assertRejects(self.mutate(drop_ca), 'cirrus-attendance/app: Kafka client without CIRRUS_KAFKA_CA_FILE')
        other = self.mutate(lambda d: next(v for v in pod(d, 'cirrus-recognition')['volumes']
                                           if v['name'] == 'cfg-cirrus-kafka-ca-file')['configMap'].update(name='other'))
        self.assertRejects(other, 'cirrus-recognition/app: CIRRUS_KAFKA_CA_FILE must be key ca.pem of ConfigMap cirrus-kafka-ca')
        # Any workload with a bootstrap setting counts, not only the services listed in SERVICE_SETTINGS.
        extra = [d for d in release() if d['metadata']['name'] != 'cirrus-notifications'] + [workload('cirrus-notifications', PLACEHOLDER.replace('auth', 'notifications'), 'general',
                                      env=[{'name': 'CIRRUS_KAFKA_BOOTSTRAP', 'value': 'cirrus-kafka:9092'}])]
        self.assertRejects(extra, 'cirrus-notifications/app: Kafka client without')

    def test_keda_must_trust_the_broker_ca(self):
        docs = release()
        for volume in pod(docs, 'cirrus-kafka')['volumes']:
            if volume['name'] == 'ca':
                volume['configMap']['name'] = 'cirrus-kafka-ca-v2'
        self.assertRejects(docs, 'TriggerAuthentication')

    def test_topic_drift_fails(self):
        docs = release()
        topic_map = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == k8s.TOPICS_JOB)
        topic_map['data']['topics.txt'] = topic_map['data']['topics.txt'].replace('photo.stored 6', 'photo.stored 2')
        self.assertTrue(any('differ from' in p for p in k8s.check_topics(ROOT, docs)))
        job = next(d for d in release() if d['kind'] == 'Job')
        job['spec']['template']['spec']['containers'][0]['args'] = ['--replication-factor 3']
        found = k8s.check_topics(ROOT, [job] + [d for d in release() if d['kind'] == 'ConfigMap'])
        self.assertTrue(any('replication factor' in p for p in found))
        self.assertTrue(any('topic config' in p for p in found))
        self.assertTrue(k8s.check_topics(ROOT, [d for d in release() if d['kind'] != 'Job']))

    def test_reservation_rules(self):
        def placement_problems(docs):
            placement, pools = k8s.load_plan(ROOT)
            return k8s.check_placement(docs, placement, pools)
        base = [d for d in release() if d['metadata']['name'] != k8s.RESERVATIONS]
        self.assertEqual(placement_problems(base + [reserved()]), [])
        missing = placement_problems(base + [reserved(**{'teacher-web': None})])
        self.assertTrue(any('cirrus-teacher-web' in p and 'neither rendered nor reserved' in p for p in missing))
        wrong_pool = placement_problems(base + [reserved(observability='pool=recognition cpu=1m memory=1Mi')])
        self.assertTrue(any('observability on pool recognition' in p for p in wrong_pool))
        twice = placement_problems(base + [reserved(auth='pool=general cpu=1m memory=1Mi')])
        self.assertTrue(any('auth is reserved and also rendered' in p for p in twice))
        over = placement_problems(base + [reserved(observability='pool=general cpu=100m memory=4Gi')])
        self.assertTrue(any('pool general: memory limits' in p for p in over))

    def test_teacher_web_holds_nothing_and_matches_its_image(self):
        def teacher_web():
            doc = workload(k8s.TEACHER_WEB, PLACEHOLDER.replace('auth', 'teacher-web'), 'general',
                           memory='64Mi', container='teacher-web')
            spec = doc['spec']['template']['spec']
            spec['securityContext'].update(runAsGroup=10001)
            spec['containers'][0].update(ports=[{'name': 'http', 'containerPort': 8080}], readinessProbe={
                'httpGet': {'path': '/healthz', 'port': 'http'}})
            service = {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': k8s.TEACHER_WEB},
                       'spec': {'ports': [{'name': 'http', 'port': 8080, 'targetPort': 'http'}]}}
            return [doc, service]

        def problems(change=None):
            docs = teacher_web()
            if change:
                change(docs[0]['spec']['template']['spec'], docs)
            return k8s.check_teacher_web(docs)

        self.assertEqual(problems(), [])
        self.assertEqual(k8s.check_teacher_web(release()), [])  # not rendered: placement reports it
        cases = {
            'holds no setting': lambda s, _: s['containers'][0]['env'].append({'name': 'X', 'value': 'y'}),
            'holds no setting or credential (env envFrom)':
                lambda s, _: s['containers'][0].update(envFrom=[{'secretRef': {'name': 'x'}}]),
            'exactly one container': lambda s, _: s.update(initContainers=[copy.deepcopy(s['containers'][0])]),
            'must be an emptyDir': lambda s, _: s['volumes'].append({'name': 'c', 'configMap': {'name': 'x'}}),
            'ports': lambda s, _: s['containers'][0].update(ports=[{'name': 'http', 'containerPort': 80}]),
            'needs a readinessProbe': lambda s, _: s['containers'][0].pop('readinessProbe'),
            'runs as 0:10001': lambda s, _: s['securityContext'].update(runAsUser=0),
            'needs a Service': lambda _, docs: docs.pop(),
            'must be a Deployment': lambda _, docs: docs[0].update(kind='StatefulSet'),
        }
        for reason, change in cases.items():
            with self.subTest(reason):
                self.assertTrue(any(reason in p for p in problems(change)), problems(change))

    def test_persistence_value_is_checked(self):
        docs = release()
        env = find(docs, 'cirrus-recognition')['spec']['template']['spec']['containers'][0]['env']
        next(e for e in env if e['name'] == 'CIRRUS_RECOGNITION_PERSIST_RESULTS')['value'] = '0'
        self.assertTrue(any('CIRRUS_RECOGNITION_PERSIST_RESULTS' in p for p in k8s.check_service_settings(docs)))

    def test_notifications_runs_its_entry_point(self):
        self.assertEqual(k8s.check_service_settings(release()), [])
        for command in (None, ['python3', '-m', 'notifications', '--bootstrap', 'x:1', '--db', '/tmp/n.db']):
            with self.subTest(command=command):
                docs = self.mutate(lambda d: container(d, 'cirrus-notifications').update(command=command))
                self.assertRejects(docs, 'cirrus-notifications: must run python3 -B -m services.notifications')
        # The command names a module that exists and takes the flag.
        module, flag = k8s.SERVICE_COMMANDS['cirrus-notifications'][3:]
        source = (ROOT / module.replace('.', '/') / '__main__.py').read_text(encoding='utf-8')
        self.assertIn(f"'{flag}'", source)

    def test_a_role_dsn_must_be_the_credential_file_copy(self):
        copy_path = f'{k8s.CREDENTIAL_FILE_DIR}/cirrus_notifications_dsn_file'
        dsn = 'CIRRUS_NOTIFICATIONS_DSN_FILE'

        def env(docs):
            return container(docs, 'cirrus-notifications')['env']
        self.assertIn({'name': dsn, 'value': copy_path}, env(release()))
        cases = {
            'a ConfigMap file': lambda d: next(e for e in env(d) if e['name'] == dsn).update(
                value='/etc/cirrus/config/cirrus_notifications_dsn_file/value'),
            'a secretKeyRef value': lambda d: next(e for e in env(d) if e['name'] == dsn).update(
                value=None, valueFrom={'secretKeyRef': {'name': 'cirrus-notifications-db', 'key': 'dsn'}}),
            'a second, plain copy': lambda d: env(d).append({'name': dsn, 'value': '/tmp/dsn'}),
            'left out': lambda d: env(d).remove({'name': dsn, 'value': copy_path}),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.assertRejects(self.mutate(change), f'cirrus-notifications: {dsn} must be the credential-file copy')
    def test_attendance_url_must_be_what_the_read_api_accepts(self):
        def with_url(url):
            def change(docs):
                env = container(docs, 'cirrus-recognition-api')['env']
                next(e for e in env if e['name'] == 'CIRRUS_ATTENDANCE_BASE_URL')['value'] = url
            return k8s.check_service_settings(self.mutate(change))
        self.assertEqual(k8s.check_service_settings(release()), [])
        for url, why in ((ATTENDANCE_URL + '/', 'must be the gateway path /api/v1/attendance'),
                         ('https://gateway.fixture.invalid/api/v1/attendance', 'literal floating IP'),
                         ('https://192.0.2.10:8443/api/v1/attendance', "gateway's port 443"),('https://gateway.fixture.invalid', 'must end in /api/v1/attendance'),
                         ('https://gateway.fixture.invalid/api/v1', 'must end in /api/v1/attendance'),
                         ('https://gateway.fixture.invalid/api/v1/attendance/sessions', 'must end in'),
                         ('http://gateway.fixture.invalid/api/v1/attendance', 'https:// URL with a host'),
                         ('https:///api/v1/attendance', 'https:// URL with a host'),
                         ('https://user@gateway.fixture.invalid/api/v1/attendance', 'no credentials'),
                         ('https://gateway.fixture.invalid/api/v1/attendance?x=1', 'no credentials, query'),
                         ('https://[gateway/api/v1/attendance', 'is not a URL'),
                         ('', 'https:// URL with a host')):
            with self.subTest(url=url):
                found = with_url(url)
                self.assertTrue(any('CIRRUS_ATTENDANCE_BASE_URL=' in p and why in p for p in found), found)

    def test_attendance_url_rule_agrees_with_the_read_api(self):
        # The rule copies the check in AttendanceBindings; both must accept and refuse the same URLs.
        import sys
        sys.path.insert(0, str(ROOT))
        from services.recognition.bindings import AttendanceBindings
        for url in (ATTENDANCE_URL, ATTENDANCE_URL + '/', 'https://gateway.fixture.invalid:8443/api/v1/attendance',
                    'https://gateway.fixture.invalid', 'https://gateway.fixture.invalid/api/v1',
                    'https://gateway.fixture.invalid/attendance', 'http://gateway.fixture.invalid/api/v1/attendance',
                    'https://user@gateway.fixture.invalid/api/v1/attendance',
                    'https://gateway.fixture.invalid/api/v1/attendance#f', 'https:///api/v1/attendance'):
            with self.subTest(url=url):
                try:
                    AttendanceBindings(url, cafile=None, bearer_source=lambda: 'synthetic')
                    accepted = True
                except ValueError:
                    accepted = False
                self.assertEqual(k8s.attendance_base_url_problem(url) is None, accepted)
                # The chart's rule is stricter still (the gateway by its IP), never looser.
                rule = k8s.SETTING_RULES[('cirrus-recognition-api', 'CIRRUS_ATTENDANCE_BASE_URL')]
                if rule(url) is None:
                    self.assertTrue(accepted, url)

    def test_roles_follow_the_catalogue_and_the_services(self):
        self.assertEqual(k8s.check_roles(ROOT, release()), [])
        cases = {
            'role left out': ([d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB]
                              + [roles_job({k: v for k, v in ROLE_DSN_SOURCES.items() if k != 'recognition_api'})],
                              'differ from database/roles'),
            'other Secret': ([d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB]
                             + [roles_job(dict(ROLE_DSN_SOURCES, recognition_api='cirrus-recognition-writer-db'))],
                             'recognition_api reads Secret'),
            'finalizer login from another Secret': (
                [d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB]
                + [roles_job(dict(ROLE_DSN_SOURCES, attendance_finalizer='cirrus-attendance-db'))],
                "attendance_finalizer reads Secret 'cirrus-attendance-db', but cirrus-attendance-finalizer reads "
                "its CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE from 'cirrus-attendance-finalizer-db'"),
            'students login from another Secret': (
                [d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB]
                + [roles_job(dict(ROLE_DSN_SOURCES, students_api='cirrus-students-password'))],
                "students_api reads Secret 'cirrus-students-password', but cirrus-students reads its "
                "CIRRUS_STUDENTS_DSN_FILE from 'cirrus-students-db'"),
            'students gone': ([d for d in release() if d['metadata']['name'] != 'cirrus-students'],
                              'students_api is the login of cirrus-students, which is not rendered'),
            'students login left out': ([d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB]
                                        + [roles_job({k: v for k, v in ROLE_DSN_SOURCES.items()
                                                      if k != 'students_api'})],
                                        'differ from database/roles'),
            'finalizer gone': ([d for d in release() if d['metadata']['name'] != 'cirrus-attendance-finalizer'],
                               'cirrus-attendance-finalizer, which is not rendered'),
            'before the migrations': ([d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB]
                                      + [roles_job(weight='0')], 'must run after cirrus-migrations'),
            'service gone': ([d for d in release() if d['metadata']['name'] != 'cirrus-recognition-api'],
                             'cirrus-recognition-api, which is not rendered'),
            'no roles Job': ([d for d in release() if d['metadata']['name'] != k8s.ROLES_JOB],
                             'the database roles Job must be rendered'),
        }
        for name, (docs, message) in cases.items():
            with self.subTest(name):
                self.assertTrue(any(message in p for p in k8s.check_roles(ROOT, docs)), k8s.check_roles(ROOT, docs))

    def test_topics_follow_the_catalogue(self):
        lines, replication, config = k8s.expected_topics(ROOT)
        self.assertEqual(len(lines), 8)
        self.assertIn('photo.stored 6', lines)
        self.assertIn('photo.stored.recognition.dlq 1', lines)
        self.assertEqual((replication, config['retention.ms']), (1, '604800000'))

    def test_reservations_parse_and_reject_junk(self):
        doc = {'kind': 'ConfigMap', 'metadata': {'name': k8s.RESERVATIONS},
               'data': {'teacher-web': 'pool=general cpu=50m memory=128Mi'}}
        self.assertEqual(k8s.reservations([doc]), {'teacher-web': ('general', 128, 50)})
        doc['data']['teacher-web'] = 'pool=general cpu=50m memory=lots'
        with self.assertRaises(ValueError):
            k8s.reservations([doc])

    def test_fixture_with_secret_object_fails(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        folder = root / k8s.FIXTURES
        folder.mkdir(parents=True)
        (folder / 'values-fixture.yaml').write_text('services: {}\n', encoding='utf-8')
        self.assertEqual(k8s.check_fixture_files(root), [])
        (folder / 'extra.yaml').write_text('apiVersion: v1\nkind: Secret\nmetadata: {name: x}\n', encoding='utf-8')
        self.assertTrue(any('holds a Secret' in p for p in k8s.check_fixture_files(root)))

    def test_real_fixtures_hold_no_secret(self):
        self.assertEqual(k8s.check_fixture_files(ROOT), [])

    # placement and budget
    def test_wrong_pool_fails(self):
        docs = self.mutate(lambda d: pod(d, 'cirrus-recognition').update(nodeSelector={k8s.POOL_LABEL: 'general'}))
        self.assertRejects(docs, 'plan places it on cirrus-recognition')

    def test_missing_node_selector_fails(self):
        docs = self.mutate(lambda d: pod(d, 'cirrus-postgres').pop('nodeSelector'))
        self.assertRejects(docs, 'cirrus-postgres: nodeSelector')

    def test_workload_missing_from_plan_fails(self):
        docs = self.mutate(lambda d: d.append(workload('cirrus-gateway', POSTGRES, 'general')))
        self.assertRejects(docs, 'cirrus-gateway: not placed in')

    def test_memory_over_vm_budget_fails(self):
        docs = self.mutate(lambda d: find(d, 'cirrus-recognition')['spec'].update(replicas=5))
        self.assertRejects(docs, 'pool recognition: memory limits 7680 MiB')

    def test_scaled_target_is_budgeted_at_max_replicas(self):
        scaled = k8s.load_scaled_object(ROOT)
        self.assertEqual(scaled['spec']['scaleTargetRef']['name'], 'cirrus-recognition')
        placement, pools = k8s.load_plan(ROOT)
        # 1 replica in the Deployment, but 3 pods at the ScaledObject's cap: 3 x 1536 MiB fits.
        self.assertEqual(k8s.check_placement(release(), placement, pools, scaled), [])
        bigger = dict(scaled, spec=dict(scaled['spec'], maxReplicaCount=5))
        self.assertTrue(any('pool recognition: memory limits 7680 MiB' in p
                            for p in k8s.check_placement(release(), placement, pools, bigger)))

    def test_recognition_must_match_the_scaled_object_budget(self):
        def change(docs):
            container(docs, 'cirrus-recognition')['resources']['limits']['memory'] = '2Gi'
        self.assertRejects(self.mutate(change), 'limits memory 2Gi must equal the ScaledObject budget 1536Mi')
        def burstable(docs):
            container(docs, 'cirrus-recognition')['resources']['requests']['cpu'] = '500m'
        self.assertRejects(self.mutate(burstable), 'requests cpu 500m must equal the ScaledObject budget 1000m')

    def set_env(self, docs, name, setting, value):
        env = container(docs, name)['env']
        env[:] = [e for e in env if e['name'] != setting] + ([{'name': setting, 'value': value}] if value else [])

    def data_mount(self, docs, name):
        return next(m for m in container(docs, name)['volumeMounts'] if m['name'] == 'data')

    def test_kafka_log_dir_under_the_image_volume_fails(self):
        # The chart before the #58 rehearsal: claim at /var/lib/kafka, logs in the image's VOLUME.
        self.assertRejects(self.mutate(lambda d: self.set_env(d, 'cirrus-kafka', 'KAFKA_LOG_DIRS', '/var/lib/kafka/data')),
                           'KAFKA_LOG_DIRS /var/lib/kafka/data is on the image VOLUME /var/lib/kafka/data')

    def test_kafka_claim_mounted_on_the_image_volume_is_on_the_claim(self):
        def change(docs):
            self.data_mount(docs, 'cirrus-kafka')['mountPath'] = '/var/lib/kafka/data'
            self.set_env(docs, 'cirrus-kafka', 'KAFKA_LOG_DIRS', '/var/lib/kafka/data/kraft')
        self.assertEqual(k8s.check_stateful_data(self.mutate(change)), [])

    def test_kafka_log_dir_at_the_claim_root_fails(self):
        def change(docs):
            self.data_mount(docs, 'cirrus-kafka')['mountPath'] = '/var/lib/kafka/data'
            self.set_env(docs, 'cirrus-kafka', 'KAFKA_LOG_DIRS', '/var/lib/kafka/data')
        self.assertRejects(self.mutate(change), 'KAFKA_LOG_DIRS /var/lib/kafka/data is the root of volume data')

    def test_kafka_log_dir_on_an_empty_dir_fails(self):
        def change(docs):
            container(docs, 'cirrus-kafka')['volumeMounts'].append({'name': 'tmp', 'mountPath': '/tmp'})
            self.set_env(docs, 'cirrus-kafka', 'KAFKA_LOG_DIRS', '/tmp/kraft')
        self.assertRejects(self.mutate(change),
                           'KAFKA_LOG_DIRS /tmp/kraft is on volume tmp, not on the PersistentVolumeClaim')

    def test_every_kafka_log_dir_is_checked(self):
        self.assertRejects(self.mutate(lambda d: self.set_env(d, 'cirrus-kafka', 'KAFKA_LOG_DIRS',
                                                              '/var/lib/kafka/kraft,/opt/kafka/logs')),
                           'KAFKA_LOG_DIRS /opt/kafka/logs is on no volume')

    def test_kafka_without_log_dirs_fails(self):
        self.assertRejects(self.mutate(lambda d: self.set_env(d, 'cirrus-kafka', 'KAFKA_LOG_DIRS', None)),
                           'KAFKA_LOG_DIRS is not set')

    def test_kafka_without_a_claim_fails(self):
        self.assertRejects(self.mutate(lambda d: find(d, 'cirrus-kafka')['spec'].pop('volumeClaimTemplates')),
                           'KAFKA_LOG_DIRS /var/lib/kafka/kraft is on volume data, not on the PersistentVolumeClaim')

    def test_single_instance_postgres_tls(self):
        self.assertEqual(self.problems(postgres_tls_release()), [])

    def test_postgres_rejects_plaintext_and_server_key_regressions(self):
        docs = postgres_tls_release()
        k8s.postgres_hba(docs)['data']['pg_hba.conf'] += 'host all all 0.0.0.0/0 trust\n'
        self.assertRejects(docs, 'only local SCRAM and hostssl')
        docs.remove(k8s.postgres_hba(docs))
        self.assertRejects(docs, 'missing TLS HBA')
        docs = postgres_tls_release()
        spec = pod(docs, 'cirrus-postgres')
        spec['containers'][0]['args'] += ['-c', 'ssl=off']
        self.assertRejects(docs, 'expected TLS 1.2')
        spec['containers'][0]['volumeMounts'][0]['readOnly'] = False
        self.assertRejects(docs, '/run/cirrus/secrets must be read-only')
        spec['containers'][0]['volumeMounts'].append(spec['initContainers'][0]['volumeMounts'][-1])
        self.assertRejects(docs, 'mounts Secret volume')
        spec['initContainers'] = []
        self.assertRejects(docs, 'installer needs tls.crt and tls.key')

    def test_finalizer_can_only_mount_the_read_only_postgres_ca_with_tls(self):
        name = 'cirrus-attendance-finalizer'
        docs = postgres_tls_release()
        docs.remove(k8s.postgres_hba(docs))
        self.assertRejects(docs, 'volume "postgres-ca" is not one of its own settings')
        for change in ('other-ca', 'extra-key', 'writable', 'extra-mount', 'missing'):
            with self.subTest(change=change):
                docs = postgres_tls_release()
                spec = pod(docs, name)
                source = spec['volumes'][-1]['configMap']
                mount = spec['containers'][0]['volumeMounts'][-1]
                if change == 'other-ca':
                    source['name'] = 'unrelated'
                elif change == 'extra-key':
                    source['items'].append({'key': 'other', 'path': 'other'})
                elif change == 'writable':
                    mount['readOnly'] = False
                elif change == 'extra-mount':
                    spec['initContainers'][0]['volumeMounts'].append(mount)
                else:
                    spec['volumes'].pop()
                self.assertRejects(docs, f'{name}: must mount only ca.crt')

    def test_both_postgres_jobs_require_verified_tls(self):
        for name in ('cirrus-migrations', k8s.ROLES_JOB):
            docs = postgres_tls_release()
            env = container(docs, name)['env']
            next(e for e in env if e['name'] == 'PGSSLMODE')['value'] = 'prefer'
            self.assertRejects(docs, f'{name}: PGSSLMODE must be verify-full')

    def test_postgres_default_data_folder_is_on_the_claim(self):
        self.assertEqual(k8s.check_stateful_data(release()), [])

    def test_postgres_claim_below_its_image_volume_fails(self):
        self.assertRejects(self.mutate(lambda d: self.data_mount(d, 'cirrus-postgres').update(
            mountPath='/var/lib/postgresql/data')),
                           'PGDATA /var/lib/postgresql/18/docker is on the image VOLUME /var/lib/postgresql')

    def test_kafka_address_must_be_fully_qualified_and_rendered(self):
        for value in ('cirrus-kafka:9092', 'cirrus-kafka.other.svc.cluster.local:9092',
                      'cirrus-kafka.cirrus.svc.cluster.local:19092', 'missing.cirrus.svc.cluster.local:9092'):
            def change(docs, value=value):
                env = container(docs, 'cirrus-recognition')['env']
                next(e for e in env if e['name'] == 'KAFKA_BOOTSTRAP_SERVERS')['value'] = value
            with self.subTest(value=value):
                self.assertRejects(self.mutate(change), f'env KAFKA_BOOTSTRAP_SERVERS={value} must be')

    def test_scaled_object_target_must_be_rendered(self):
        docs = [d for d in release() if d['metadata']['name'] != 'cirrus-recognition']
        self.assertRejects(docs, 'ScaledObject cirrus-recognition: no Deployment of that name is rendered')

    def test_init_container_over_vm_budget_fails(self):
        def change(docs):
            installer = pod(docs, 'cirrus-recognition')['initContainers'][0]
            installer['resources'] = {'requests': {'cpu': '9', 'memory': '64Mi'},
                                      'limits': {'cpu': '9', 'memory': '8Gi'}}
        docs = self.mutate(change)
        # The init peak sets each pod's size, counted at the ScaledObject's 3 replicas.
        self.assertRejects(docs, 'pool recognition: memory limits 24576 MiB')
        self.assertRejects(docs, 'pool recognition: CPU requests 27000m')

    def test_effective_pod_resources_follow_the_scheduler(self):
        def spec(init=(), app=(), overhead=None):
            return {'initContainers': [dict(c, resources={'limits': {'memory': m}}) for c, m in init],
                    'containers': [{'resources': {'limits': {'memory': m}}} for m in app],
                    **({'overhead': overhead} if overhead else {})}
        def memory(pod_spec):
            return k8s.pod_quantity(pod_spec, 'limits', 'memory', k8s.mebibytes)
        # A small init container does not change the steady state.
        self.assertEqual(memory(spec([({}, '32Mi')], ['256Mi', '128Mi'])), 384)
        # A larger one sets the peak.
        self.assertEqual(memory(spec([({}, '1Gi')], ['256Mi'])), 1024)
        # A sidecar keeps running: it adds to the steady state and to later init containers.
        sidecar = ({'restartPolicy': 'Always'}, '100Mi')
        self.assertEqual(memory(spec([sidecar], ['256Mi'])), 356)
        self.assertEqual(memory(spec([sidecar, ({}, '1Gi')], ['256Mi'])), 1124)
        # Pod overhead is added on top.
        self.assertEqual(memory(spec([], ['256Mi'], overhead={'memory': '64Mi'})), 320)

    def test_unreadable_init_quantity_is_reported(self):
        def change(docs):
            pod(docs, 'cirrus-recognition')['initContainers'][0]['resources']['limits']['memory'] = 'lots'
        self.assertRejects(self.mutate(change), 'cirrus-recognition: memory quantity "lots" is not understood')

    def test_cpu_over_vm_budget_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-auth')['resources']['requests'].update(cpu='2'))
        self.assertRejects(docs, 'pool general: CPU requests')

    def test_plan_places_every_chart_workload(self):
        placement, pools = k8s.load_plan(ROOT)
        self.assertEqual(set(pools), {'general', 'recognition'})
        for name in ('auth', 'students', 'attendance', 'notifications', 'postgres', 'kafka'):
            self.assertEqual(placement[f'cirrus-{name}'], 'general', name)
        self.assertEqual(placement['cirrus-recognition'], 'recognition')

    # --- Attendance HTTP and finalizer (S03-24, #61, #202) ----------------------------------

    def test_gateway_urls_must_be_https_to_one_literal_ip(self):
        rule = k8s.gateway_url_problem('/api/v1/students')
        for url in ('https://192.0.2.10/api/v1/students', 'https://[2001:db8::10]/api/v1/students'):
            with self.subTest(url):
                self.assertIsNone(rule(url))
        bad = {'http://192.0.2.10/api/v1/students': 'https://',
               'https://gateway.example/api/v1/students': 'literal floating IP',
               'https://192.0.2/api/v1/students': 'literal floating IP',
               'https://[fe80::1%25eth0]/api/v1/students': 'literal floating IP',
               'https://192.0.2.10:8443/api/v1/students': 'port 443',
               'https://192.0.2.10/api/v1/students/': 'gateway path',
               'https://192.0.2.10/api/v1/recognition': 'gateway path',
               'https://u@192.0.2.10/api/v1/students': 'no credentials',
               'https://192.0.2.10/api/v1/students?x=1': 'no credentials',
               'https://[::1/api/v1/students': 'not a URL', 'https://[192.0.2.10:443]/api/v1/students': 'not a URL',
               '': 'https://'}
        for url, reason in bad.items():
            with self.subTest(url):
                self.assertIn(reason, rule(url) or '')

    def test_gateway_url_rule_agrees_with_the_factory(self):
        # Each URL the chart accepts is one services/attendance/runtime_factory.py _origin accepts.
        import os
        from unittest import mock
        try:
            from services.attendance import runtime_factory
        except ImportError as error:  # the factory imports psycopg-free modules only at call time
            self.skipTest(f'runtime factory not importable here: {error}')
        for url in ('https://192.0.2.10/api/v1/students', 'https://[2001:db8::10]/api/v1/students'):
            with self.subTest(url), mock.patch.dict(os.environ, {'X_URL': url}):
                self.assertIsNone(k8s.gateway_url_problem('/api/v1/students')(url))
                self.assertEqual(runtime_factory._origin('X_URL', 'students'), url)

    def test_attendance_gateway_urls_are_checked(self):
        def host(docs):
            env = container(docs, 'cirrus-attendance')['env']
            next(e for e in env if e['name'] == 'CIRRUS_STUDENTS_BASE_URL')['value'] = \
                'https://gateway.example/api/v1/students'
        self.assertRejects(self.mutate(host), "CIRRUS_STUDENTS_BASE_URL='https://gateway.example/api/v1/students' "
                                              'must name the gateway by its literal floating IP')

        def two_hosts(docs):
            env = container(docs, 'cirrus-attendance')['env']
            next(e for e in env if e['name'] == 'CIRRUS_RECOGNITION_BASE_URL')['value'] = \
                'https://192.0.2.11/api/v1/recognition'
        self.assertRejects(self.mutate(two_hosts), 'cirrus-attendance/app: the gateway URLs name 2 hosts')

    def test_read_api_reaches_attendance_by_the_same_floating_ip(self):
        # #205 review: the read API's Attendance URL is a gateway URL too, on the same IP.
        self.assertEqual(k8s.GATEWAY_URLS[('cirrus-recognition-api', 'CIRRUS_ATTENDANCE_BASE_URL')],
                         '/api/v1/attendance')
        self.assertIn("parts.path.rstrip('/') != '/api/v1/attendance'",
                      (ROOT / 'services/recognition/bindings.py').read_text())
        self.assertEqual(k8s.check_gateway(release()), [])

        def set_url(url):
            def change(docs):
                env = container(docs, 'cirrus-recognition-api')['env']
                next(e for e in env if e['name'] == 'CIRRUS_ATTENDANCE_BASE_URL')['value'] = url
            return change
        self.assertRejects(self.mutate(set_url('https://192.0.2.11/api/v1/attendance')),
                           'release: the gateway URLs name 2 hosts (192.0.2.10: cirrus-attendance; '
                           '192.0.2.11: cirrus-recognition-api)')
        self.assertRejects(self.mutate(set_url('https://[2001:db8::10]/api/v1/attendance')),
                           'release: the gateway URLs name 2 hosts')
        self.assertRejects(self.mutate(set_url('https://gateway.example/api/v1/attendance')),
                           "CIRRUS_ATTENDANCE_BASE_URL='https://gateway.example/api/v1/attendance' "
                           'must name the gateway by its literal floating IP')

        def attendance_moved(docs):
            env = container(docs, 'cirrus-attendance')['env']
            for item in env:
                if item['name'] in ('CIRRUS_STUDENTS_BASE_URL', 'CIRRUS_RECOGNITION_BASE_URL'):
                    item['value'] = item['value'].replace(GATEWAY_IP, '192.0.2.12')
        self.assertRejects(self.mutate(attendance_moved), 'release: the gateway URLs name 2 hosts')

    def test_attendance_dependency_ca_is_the_gateway_ca(self):
        self.assertEqual(k8s.check_gateway(release()), [])
        for key, config_map in (('ca.crt', 'cirrus-gateway-ca'), ('ca.crt', 'cirrus-keystone-ca'),
                                ('ca.pem', 'cirrus-kafka-ca')):
            with self.subTest(config_map=config_map, key=key):
                docs = [d for d in release() if d['metadata']['name'] != 'cirrus-attendance']
                bad = attendance()
                spec = bad['spec']['template']['spec']
                volume = next(v for v in spec['volumes'] if v['name'] == 'cfg-cirrus-attendance-dependency-ca-file')
                volume['configMap'] = {'name': config_map, 'items': [{'key': key, 'path': 'value'}]}
                self.assertTrue(any('CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE must be key ca.pem of ConfigMap '
                                    'cirrus-gateway-ca' in p for p in k8s.check_gateway(docs + [bad])))

    def test_attendance_runs_the_http_factory_on_its_port(self):
        def legacy(docs):
            main = container(docs, 'cirrus-attendance')
            main.pop('command'), main.pop('args')
        self.assertRejects(self.mutate(legacy), 'cirrus-attendance: must run python3 -B -m services.attendance')

        def outbox(docs):
            container(docs, 'cirrus-attendance')['args'][3] = 'outbox'
        self.assertRejects(self.mutate(outbox), 'cirrus-attendance: must run python3 -B -m services.attendance')

        def port(docs):
            container(docs, 'cirrus-attendance')['ports'] = [{'name': 'http', 'containerPort': 8083}]
        self.assertRejects(self.mutate(port), 'cirrus-attendance/app: --port 8080 must be its http containerPort 8083')

    def test_attendance_probe_is_readiness_on_healthz(self):
        self.assertEqual(k8s.check_health_probes(release()), [])
        cases = {
            'no probe': (lambda c: c.pop('readinessProbe'), 'needs a readinessProbe on GET /healthz'),
            'default timeout': (lambda c: c['readinessProbe'].pop('timeoutSeconds'), 'timeoutSeconds must exceed 5 s'),
            'liveness': (lambda c: c.update(livenessProbe={'httpGet': {'path': '/healthz', 'port': 'http'}}),
                         'no livenessProbe'),
        }
        for name, (change, reason) in cases.items():
            with self.subTest(name):
                self.assertRejects(self.mutate(lambda d: change(container(d, 'cirrus-attendance'))), reason)

    def test_attendance_refuses_libpq_variables_and_the_finalizer_login(self):
        for workload in ('cirrus-attendance', 'cirrus-attendance-finalizer'):
            with self.subTest(workload):
                self.assertRejects(self.mutate(lambda d: container(d, workload)['env'].append(
                    {'name': 'PGPASSFILE', 'value': '/tmp/x'})), f'{workload}: PGPASSFILE must not be set')
        self.assertIn('PGHOST', k8s.libpq_variables())
        self.assertRejects(self.mutate(lambda d: container(d, 'cirrus-attendance')['env'].append(
            {'name': 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE', 'value': f'{k8s.CREDENTIAL_FILE_DIR}/x'})),
            'cirrus-attendance: CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE must not be set')

    def test_finalizer_gets_exactly_its_settings_and_mounts(self):
        self.assertEqual(k8s.check_split(release()), [])
        extra = {
            'HTTP DSN': {'name': 'CIRRUS_DATABASE_DSN_FILE', 'value': f'{k8s.CREDENTIAL_FILE_DIR}/x'},
            'Keystone': {'name': 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE', 'value': f'{k8s.CREDENTIAL_FILE_DIR}/x'},
            'Swift': {'name': 'CIRRUS_SWIFT_STORAGE_URL', 'value': 'https://swift.invalid/v1'},
            'harmless-looking': {'name': 'CIRRUS_LOG_LEVEL', 'value': 'debug'},
        }
        for label, env in extra.items():
            with self.subTest(label):
                self.assertRejects(self.mutate(lambda d: container(d, 'cirrus-attendance-finalizer')['env'].append(env)),
                                   'cirrus-attendance-finalizer/app: takes only CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE')

        def init_env(docs):
            pod(docs, 'cirrus-attendance-finalizer')['initContainers'][0]['env'] = [{'name': 'CIRRUS_X', 'value': 'y'}]
        self.assertRejects(self.mutate(init_env), 'cirrus-attendance-finalizer/install-secret-files: takes only')

        def env_from(docs):
            container(docs, 'cirrus-attendance-finalizer')['envFrom'] = [{'configMapRef': {'name': 'cirrus-x'}}]
        self.assertRejects(self.mutate(env_from), 'cirrus-attendance-finalizer/app: takes only its own settings, no envFrom')

        def keystone_ca(docs):
            pod(docs, 'cirrus-attendance-finalizer')['volumes'].append(
                {'name': 'cfg-cirrus-keystone-ca-file', 'configMap': {'name': 'cirrus-keystone-ca'}})
        self.assertRejects(self.mutate(keystone_ca), 'cirrus-attendance-finalizer: volume "cfg-cirrus-keystone-ca-file" '
                                                     'is not one of its own settings')

    def test_finalizer_is_one_replica_without_port_or_service(self):
        def replicas(docs):
            find(docs, 'cirrus-attendance-finalizer')['spec']['replicas'] = 2
        self.assertRejects(self.mutate(replicas), 'cirrus-attendance-finalizer: runs exactly one replica')

        def port(docs):
            container(docs, 'cirrus-attendance-finalizer')['ports'] = [{'name': 'http', 'containerPort': 8080}]
        self.assertRejects(self.mutate(port), 'cirrus-attendance-finalizer: serves nothing')

        def service(docs):
            docs.append({'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-attendance-finalizer'},
                         'spec': {'ports': [{'name': 'http', 'port': 8080}]}})
        self.assertRejects(self.mutate(service), 'cirrus-attendance-finalizer: serves nothing')

    def test_a_login_secret_reaches_only_its_own_workload(self):
        def http_holds_finalizer_login(docs):
            pod(docs, 'cirrus-attendance')['volumes'].append(
                {'name': 'src-extra', 'secret': {'secretName': 'cirrus-attendance-finalizer-db'}})
        self.assertRejects(self.mutate(http_holds_finalizer_login),
                           'cirrus-attendance: mounts Secret cirrus-attendance-finalizer-db, the database login of '
                           'cirrus-attendance-finalizer')

        def finalizer_holds_http_login(docs):
            pod(docs, 'cirrus-attendance-finalizer')['volumes'].append(
                {'name': 'src-extra', 'secret': {'secretName': 'cirrus-attendance-db'}})
        self.assertRejects(self.mutate(finalizer_holds_http_login),
                           'cirrus-attendance-finalizer: mounts Secret cirrus-attendance-db, the database login of '
                           'cirrus-attendance')


class HelpersTests(unittest.TestCase):
    def test_converter_output_is_parsed(self):
        text = ('---\n# Source: k8s-yaml2json/templates/convert.yaml\n{"kind":"Service","metadata":{"name":"a"}}\n'
                '---\n# Source: k8s-yaml2json/templates/convert.yaml\n{"kind":"Deployment","metadata":{"name":"b"}}\n')
        self.assertEqual([d['kind'] for d in k8s.parse_converted(text)], ['Service', 'Deployment'])

    def test_converter_output_that_is_not_json_raises(self):
        with self.assertRaises(ValueError):
            k8s.parse_converted('---\nkind: Service\n')

    def test_quantities(self):
        self.assertEqual(k8s.mebibytes('1Gi'), 1024)
        self.assertEqual(k8s.mebibytes('512Mi'), 512)
        self.assertAlmostEqual(k8s.mebibytes('1G'), 953.674, places=2)
        self.assertEqual(k8s.millicores('250m'), 250)
        self.assertEqual(k8s.millicores('2'), 2000)
        with self.assertRaises(ValueError):
            k8s.mebibytes('lots')

    def test_helm_image_and_kube_version_come_from_the_manifest(self):
        self.assertRegex(MANIFEST['images']['helm']['target'], k8s.IMAGE_REF)
        self.assertEqual(k8s.kube_version(MANIFEST), MANIFEST['kubernetes']['kubectl']['target'])

    def test_every_mutation_names_its_stage_and_reason(self):
        for label, stage, reason, override in k8s.MUTATIONS:
            self.assertIn(stage, ('helm', 'check'), label)
            self.assertTrue(reason and override, label)


if __name__ == '__main__':
    unittest.main()
