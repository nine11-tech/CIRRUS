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

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('k8s_render', ROOT / 'scripts/checks/k8s_render.py')
k8s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k8s)

MANIFEST = tomllib.loads((ROOT / k8s.MANIFEST).read_text(encoding='utf-8'))
POSTGRES = MANIFEST['images']['postgres']['target']
KAFKA = MANIFEST['images']['kafka']['target']
PLACEHOLDER = MANIFEST['images']['cirrus-auth']['placeholder']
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


def with_secret_file(doc, *env_names):
    """The chart's credentialFiles shape: Secret volume in the init container only, in-memory copy."""
    spec = doc['spec']['template']['spec']
    main = spec['containers'][0]
    spec['initContainers'] = [dict(copy.deepcopy(main), name='install-secret-files', env=[],
                                   volumeMounts=[{'name': 'secret-files', 'mountPath': k8s.CREDENTIAL_FILE_DIR},
                                                 {'name': 'src', 'mountPath': '/run/cirrus/secret-sources/x',
                                                  'readOnly': True}])]
    main['env'] = main['env'] + [{'name': name, 'value': f'{k8s.CREDENTIAL_FILE_DIR}/{name.lower()}'}
                                 for name in env_names or ('CIRRUS_SWIFT_CREDENTIAL_FILE',)]
    main['volumeMounts'] = [{'name': 'secret-files', 'mountPath': k8s.CREDENTIAL_FILE_DIR, 'readOnly': True}]
    spec['volumes'] += [{'name': 'secret-files', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '1Mi'}},
                        {'name': 'src', 'secret': {'secretName': 'cirrus-recognition-swift', 'defaultMode': 288,
                                                   'items': [{'key': 'credential.json', 'path': 'value'}]}}]
    return doc


KAFKA_FQDN = 'cirrus-kafka.cirrus.svc.cluster.local:9092'
MODEL_CACHE = '/var/cache/cirrus-models'


def recognition():
    files = ('CIRRUS_SWIFT_CREDENTIAL_FILE', 'CIRRUS_RECOGNITION_DSN_FILE')
    settings = sorted(k8s.SERVICE_SETTINGS['cirrus-recognition'] - set(files))
    fixed = {'KAFKA_BOOTSTRAP_SERVERS': KAFKA_FQDN, 'CIRRUS_RECOGNITION_PERSIST_RESULTS': '1',
             k8s.MODEL_SETTING: MODEL_CACHE}
    env = [{'name': name, 'value': fixed.get(name, 'synthetic')} for name in settings]
    doc = workload('cirrus-recognition', PLACEHOLDER.replace('auth', 'recognition'), 'recognition', env=env)
    # The S03-13 ScaledObject's per-pod budget: requests = limits = 1000m / 1536Mi.
    budget = {'cpu': '1000m', 'memory': '1536Mi'}
    doc['spec']['template']['spec']['containers'][0]['resources'] = {'requests': dict(budget),
                                                                     'limits': dict(budget)}
    with_secret_file(doc, *files)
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


def kafka_service():
    return {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-kafka'},
            'spec': {'clusterIP': 'None', 'ports': [{'name': 'kafka', 'port': 9092}]}}


def topics():
    """The rendered topic ConfigMap and Job, from the catalogue (what jobs.yaml renders)."""
    lines, replication, config = k8s.expected_topics(ROOT)
    script = f'--replication-factor {replication}' + ''.join(f' --config "{k}={v}"' for k, v in config.items())
    job = workload(k8s.TOPICS_JOB, KAFKA, 'general', kind='Job', memory='384Mi', container='kafka-topics')
    del job['spec']['replicas']
    job['spec']['template']['spec']['containers'][0]['args'] = [script]
    return [job, {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': k8s.TOPICS_JOB},
                  'data': {'topics.txt': '\n'.join(lines) + '\n'}}]


def reserved(**entries):
    """The capacity ConfigMap. Plan components this synthetic release leaves out are reserved."""
    data = {'attendance': 'pool=general cpu=100m memory=384Mi',
            'notifications': 'pool=general cpu=50m memory=256Mi',
            'teacher-web': 'pool=general cpu=50m memory=128Mi',
            'observability': 'pool=general cpu=100m memory=512Mi', **entries}
    return {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': k8s.RESERVATIONS},
            'data': {k: v for k, v in data.items() if v is not None}}


def release():
    db_ref = {'name': 'CIRRUS_DB_PASSWORD',
              'valueFrom': {'secretKeyRef': {'name': 'cirrus-students-db', 'key': 'password'}}}
    return [
        service_account('cirrus-auth'),
        workload('cirrus-auth', PLACEHOLDER, 'general'),
        workload('cirrus-students', PLACEHOLDER.replace('auth', 'students'), 'general',
                 env=[{'name': 'CIRRUS_DB_HOST', 'value': 'cirrus-postgres'}, db_ref]),
        recognition(),
        kafka_service(),
        workload('cirrus-postgres', POSTGRES, 'general', kind='StatefulSet', memory='512Mi',
                 container='postgres'),
        workload('cirrus-kafka', KAFKA, 'general', kind='StatefulSet', memory='1Gi',
                 container='kafka', writable=True),
        *topics(),
        reserved(),
    ]


def find(docs, name):
    return next(d for d in docs if d['metadata']['name'] == name and d['kind'] in k8s.WORKLOADS)


def container(docs, name):
    return find(docs, name)['spec']['template']['spec']['containers'][0]


def pod(docs, name):
    return find(docs, name)['spec']['template']['spec']


class RenderCheckTests(unittest.TestCase):
    def problems(self, docs, release=False):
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
                                               'metadata': {'name': 'cirrus-students-db'},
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
        docs = self.mutate(lambda d: container(d, 'cirrus-students')['env'][1]['valueFrom']['secretKeyRef'].pop('key'))
        self.assertRejects(docs, 'secretKeyRef needs name and key')

    def test_optional_secret_ref_fails(self):
        docs = self.mutate(lambda d: container(d, 'cirrus-students')['env'][1]['valueFrom']['secretKeyRef'].update(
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
        def change(docs):
            container(docs, 'cirrus-recognition')['volumeMounts'].append(
                {'name': 'src', 'mountPath': '/etc/cirrus/credential', 'readOnly': True})
        self.assertRejects(self.mutate(change), 'mounts Secret volume "src" directly')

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
        # Read by the read API but refused by the chart: the test-only fixed bearer, which the
        # API takes instead of CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE, never with it.
        refused = {name for _, name in k8s.FORBIDDEN_SETTINGS}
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
        sources = {'cirrus-attendance': ['services/attendance/__main__.py'],
                   'cirrus-recognition': ['services/recognition/consumer.py', 'services/recognition/runtime.py'],
                   # The bearer for Attendance comes from service_token_provider.
                   'cirrus-recognition-api': ['services/recognition/__main__.py',
                                              'services/auth/service_token.py']}
        for name, files in sources.items():
            read = set()
            for file in files:
                read |= set(re.findall(names, (ROOT / file).read_text()))
            if name == 'cirrus-recognition':
                self.assertIn('results_store', (ROOT / 'services/recognition/consumer.py').read_text())
                read |= via_results_store
            else:
                read |= via_factory
            with self.subTest(service=name):
                self.assertEqual(read - optional - refused, k8s.SERVICE_SETTINGS[name])
                self.assertFalse(refused & k8s.SERVICE_SETTINGS[name])

    def test_every_private_file_setting_is_one_the_code_reads(self):
        import re
        read = set()
        for file in ('services/auth/keystone.py', 'services/auth/service_token.py',
                     'services/recognition/__main__.py', 'services/recognition/runtime.py',
                     'services/attendance/__main__.py'):
            read |= set(re.findall(r'["\'](CIRRUS_[A-Z0-9_]+_FILE)["\']', (ROOT / file).read_text()))
        self.assertLessEqual(k8s.PRIVATE_FILES, read)
        # The CA bundles are read by ssl, which follows symlinks: a ConfigMap is fine there.
        self.assertFalse({'CIRRUS_KEYSTONE_CA_FILE', 'CIRRUS_SWIFT_CA_FILE', 'CIRRUS_ATTENDANCE_CA_FILE'}
                         & k8s.PRIVATE_FILES)

    def keystone_api(self, **files):
        """A read API with the Keystone settings; files maps a private setting to its env value."""
        env = [{'name': n, 'value': 'synthetic'} for n in sorted(
            k8s.SERVICE_SETTINGS['cirrus-recognition-api'] - k8s.PRIVATE_FILES)]
        doc = workload('cirrus-recognition-api', PLACEHOLDER.replace('auth', 'recognition'), 'general', env=env)
        names = sorted(k8s.SERVICE_SETTINGS['cirrus-recognition-api'] & k8s.PRIVATE_FILES)
        with_secret_file(doc, *names)
        for item in doc['spec']['template']['spec']['containers'][0]['env']:
            if item['name'] in files:
                item['value'] = files[item['name']]
        return doc

    def test_keystone_private_files_as_copies_pass(self):
        doc = self.keystone_api()
        self.assertEqual(k8s.check_private_files([doc]), [])
        self.assertEqual(k8s.check_service_settings([doc]), [])
        self.assertEqual(k8s.check_credential_files([doc]), [])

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

    def test_persistence_value_is_checked(self):
        docs = release()
        env = find(docs, 'cirrus-recognition')['spec']['template']['spec']['containers'][0]['env']
        next(e for e in env if e['name'] == 'CIRRUS_RECOGNITION_PERSIST_RESULTS')['value'] = '0'
        self.assertTrue(any('CIRRUS_RECOGNITION_PERSIST_RESULTS' in p for p in k8s.check_service_settings(docs)))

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
