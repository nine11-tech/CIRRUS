"""S03-23 (#60) render check for the opt-in HA data tier: each HA rule passes a good HA release and
fails each bad copy, and the x1 release is untouched by the HA checks.

Like tests/test_k8s_render.py these need no Docker: the manifests are built here in the shape the
chart renders with infrastructure/kubernetes/fixtures/values-ha.yaml. `make k8s-render` renders
the real chart with that overlay (and its bad copies, HA_MUTATIONS) in the pinned helm container.
The byte-for-byte comparison with a baseline commit (scripts/checks/ha_render_diff.py) needs
Docker and that commit; it runs here only when CIRRUS_HA_BASELINE_REF names one.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


base = load('test_k8s_render_base', ROOT / 'tests/test_k8s_render.py')
k8s = base.k8s
NS = k8s.NAMESPACE
BROKERS = [f'cirrus-kafka-{i}.cirrus-kafka.{NS}.svc.cluster.local:9092' for i in range(3)]
BOOTSTRAP = ','.join(BROKERS)
GROUP = {'app.kubernetes.io/instance': 'cirrus', 'app.kubernetes.io/component': 'postgresql'}
ROLE = k8s.POSTGRES_ROLE_LABEL
CA_DIR = '/etc/cirrus/postgres-ca'
CONNINFO = (f'host=cirrus-postgres port=5432 user=cirrus_replication passfile={k8s.CREDENTIAL_FILE_DIR}/pgpass '
            f'sslmode=verify-full sslrootcert={CA_DIR}/ca.pem')
HBA = ('local all all trust\nhostssl replication cirrus_replication all scram-sha-256\n'
       'hostssl all all all scram-sha-256\n')


def labelled(doc, **labels):
    doc['metadata']['labels'] = dict(labels)
    doc['spec'].setdefault('template', {}).setdefault('metadata', {})['labels'] = dict(labels)
    doc['spec']['selector'] = {'matchLabels': dict(labels)}
    return doc


def preferred_anti_affinity(labels):
    return {'podAntiAffinity': {'preferredDuringSchedulingIgnoredDuringExecution': [
        {'weight': 100, 'podAffinityTerm': {'topologyKey': 'kubernetes.io/hostname',
                                            'labelSelector': {'matchLabels': dict(labels)}}}]}}


def field(name, path):
    return {'name': name, 'valueFrom': {'fieldRef': {'fieldPath': path}}}


def ha_broker():
    """cirrus-kafka as kafka-ha.yaml renders it: three brokers, TLS on every listener."""
    doc = base.kafka_broker()
    labels = {'app.kubernetes.io/name': 'cirrus-kafka', 'app.kubernetes.io/instance': 'cirrus'}
    labelled(doc, **labels)
    doc['spec'].update(replicas=3, serviceName='cirrus-kafka', podManagementPolicy='Parallel')
    main = doc['spec']['template']['spec']['containers'][0]
    env = {e['name']: e['value'] for e in main['env']}
    env.update({
        'KAFKA_CONTROLLER_QUORUM_VOTERS': ','.join(
            f'{i}@cirrus-kafka-{i}.cirrus-kafka.{NS}.svc.cluster.local:9093' for i in range(3)),
        'KAFKA_CONTROLLER_LISTENER_NAMES': 'CONTROLLER',
        'KAFKA_LISTENERS': 'TLS://:9092,CONTROLLER://:9093',
        'KAFKA_ADVERTISED_LISTENERS': f'TLS://$(POD_NAME).cirrus-kafka.{NS}.svc.cluster.local:9092',
        'KAFKA_LISTENER_SECURITY_PROTOCOL_MAP': 'TLS:SSL,CONTROLLER:SSL',
        'KAFKA_DEFAULT_REPLICATION_FACTOR': '3', 'KAFKA_MIN_INSYNC_REPLICAS': '2',
        'KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR': '3', 'KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR': '3',
        'KAFKA_TRANSACTION_STATE_LOG_MIN_ISR': '2'})
    main['env'] = [field('POD_NAME', 'metadata.name'), field('KAFKA_NODE_ID', k8s.POD_INDEX)] + [
        {'name': k, 'value': v} for k, v in env.items()]
    for item in doc['spec']['template']['spec']['initContainers'] + [main]:
        item['resources']['limits']['memory'] = '768Mi' if item is main else '32Mi'
    main['readinessProbe'] = {'exec': {'command': ['sh', '-c', (
        'status=$(/opt/kafka/bin/kafka-metadata-quorum.sh --bootstrap-server "$POD_NAME...:9092" '
        '--command-config /tmp/probe.properties describe --status); '
        "leader=$(printf '%s' \"$status\" | sed -n 's/^LeaderId:[[:space:]]*//p')")]}}
    doc['spec']['template']['spec']['affinity'] = preferred_anti_affinity(labels)
    return doc


def ha_kafka_service():
    return {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-kafka'},
            'spec': {'clusterIP': 'None', 'publishNotReadyAddresses': True,
                     'selector': {'app.kubernetes.io/name': 'cirrus-kafka', 'app.kubernetes.io/instance': 'cirrus'},
                     'ports': [{'name': 'kafka', 'port': 9092}, {'name': 'controller', 'port': 9093}]}}


def pdb(name, selector, **budget):
    return {'apiVersion': 'policy/v1', 'kind': 'PodDisruptionBudget', 'metadata': {'name': name},
            'spec': {**budget, 'selector': {'matchLabels': dict(selector)}}}


def member(name, seed):
    """One PostgreSQL member as postgres-ha.yaml renders it."""
    superuser = {'name': 'POSTGRES_PASSWORD', 'valueFrom': {'secretKeyRef': {'name': 'cirrus-postgres', 'key': 'password'}}}
    doc = base.workload(name, base.POSTGRES, 'general', kind='StatefulSet', memory='512Mi', container='postgres',
                        env=[{'name': 'PGDATA', 'value': '/var/lib/postgresql/18/docker'}, superuser])
    base.with_secret_files(doc, {'POSTGRES_TLS_KEY': 'cirrus-postgres-tls', 'POSTGRES_TLS_CERT': 'cirrus-postgres-tls',
                                 'POSTGRES_REPLICATION_PASSWORD': 'cirrus-postgres-replication'}, env=False)
    base.with_claim(doc, '/var/lib/postgresql')
    doc['spec']['template']['spec']['initContainers'][0]['resources']['limits']['memory'] = '32Mi'
    labels = {'app.kubernetes.io/name': name, 'app.kubernetes.io/instance': 'cirrus'}
    labelled(doc, **labels)
    doc['spec']['template']['metadata']['labels'].update(GROUP)
    doc['spec']['serviceName'] = 'cirrus-postgres-members'
    spec = doc['spec']['template']['spec']
    spec['affinity'] = preferred_anti_affinity(GROUP)
    main = spec['containers'][0]
    credential_dir = k8s.CREDENTIAL_FILE_DIR
    main['args'] = ['postgres', '-c', 'ssl=on', '-c', f'ssl_cert_file={credential_dir}/postgres_tls_cert',
                    '-c', f'ssl_key_file={credential_dir}/postgres_tls_key', '-c', 'hba_file=/etc/cirrus/postgres/pg_hba.conf',
                    '-c', f'primary_conninfo={CONNINFO} application_name={name}']
    main['readinessProbe'] = {'exec': {'command': ['sh', '-c', (
        'if [ -f "$PGDATA/standby.signal" ]; then q="SELECT pg_is_in_recovery() AND ..."; '
        'else q="SELECT NOT pg_is_in_recovery()"; fi')]}}
    main['volumeMounts'] += [{'name': 'postgres-ca', 'mountPath': CA_DIR, 'readOnly': True},
                             {'name': 'ha-config', 'mountPath': '/etc/cirrus/postgres', 'readOnly': True}]
    spec['volumes'] += [
        {'name': 'postgres-ca', 'configMap': {'name': 'cirrus-postgres-ca', 'items': [{'key': 'ca.pem', 'path': 'ca.pem'}]}},
        {'name': 'ha-config', 'configMap': {'name': 'cirrus-postgres-ha',
                                            'items': [{'key': 'pg_hba.conf', 'path': 'pg_hba.conf'}]}}]
    if not seed:
        clone = copy.deepcopy(main)
        clone.update(name='clone-standby', env=[{'name': 'PGDATA', 'value': '/var/lib/postgresql/18/docker'}])
        clone.pop('readinessProbe')
        clone.pop('args')
        spec['initContainers'].append(clone)
    return doc


def with_postgres_ca(job):
    spec = job['spec']['template']['spec']
    main = spec['containers'][0]
    main['env'] = main['env'] + [{'name': 'PGHOST', 'value': 'cirrus-postgres'},
                                 {'name': 'PGSSLMODE', 'value': 'verify-full'},
                                 {'name': 'PGSSLROOTCERT', 'value': f'{CA_DIR}/ca.pem'}]
    main['volumeMounts'] = main.get('volumeMounts', []) + [{'name': 'postgres-ca', 'mountPath': CA_DIR, 'readOnly': True}]
    spec['volumes'].append({'name': 'postgres-ca', 'configMap': {'name': 'cirrus-postgres-ca',
                                                                 'items': [{'key': 'ca.pem', 'path': 'ca.pem'}]}})
    return job


def ha_topics():
    job, config_map = base.topics()
    main = job['spec']['template']['spec']['containers'][0]
    lines, _, config = k8s.expected_topics(ROOT)
    config = {**config, 'min.insync.replicas': '2'}
    main['args'] = [("printf '%s\\n' security.protocol=SSL ssl.truststore.type=PEM "
                     'ssl.truststore.location=/etc/cirrus/kafka-ca/ca.pem ssl.endpoint.identification.algorithm=https '
                     '> /tmp/client.properties; "$bin" --bootstrap-server "$BOOTSTRAP" --command-config '
                     '/tmp/client.properties --create --replication-factor 3'
                     + ''.join(f' --config "{k}={v}"' for k, v in config.items())
                     + '; "$cfg" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties '
                     '--alter --entity-type topics --entity-name "$name" --add-config "min.insync.replicas=2"; '
                     'summary=$("$bin" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties '
                     "--describe); rf=$(printf '%s' \"$summary\" | sed -n 's/.*ReplicationFactor: *//p')")]
    main['env'] = [{'name': 'BOOTSTRAP', 'value': BOOTSTRAP}]
    return [job, config_map]


def set_bootstrap(doc):
    if doc['kind'] not in k8s.WORKLOADS:
        return doc
    for item in doc['spec']['template']['spec']['containers']:
        for env in item.get('env') or []:
            if env['name'] in k8s.KAFKA_BOOTSTRAP_SETTINGS:
                env['value'] = BOOTSTRAP
    return doc


def ha_release():
    """The x1 release of tests/test_k8s_render.py with the HA data tier, as values-ha.yaml renders it:
    the general-pool applications at 0 replicas (the #206 rehearsal window)."""
    docs = []
    for doc in base.release():
        name, kind = doc['metadata']['name'], doc['kind']
        if name in ('cirrus-kafka', 'cirrus-postgres', k8s.TOPICS_JOB):
            continue
        if kind == 'Deployment' and name not in ('cirrus-recognition', 'cirrus-attendance-finalizer'):
            doc['spec']['replicas'] = 0
        if name in k8s.POSTGRES_JOBS:
            with_postgres_ca(doc)
        docs.append(set_bootstrap(doc))
    docs += [
        ha_kafka_service(), ha_broker(),
        pdb('cirrus-kafka', {'app.kubernetes.io/name': 'cirrus-kafka', 'app.kubernetes.io/instance': 'cirrus'},
            maxUnavailable=1),
        *ha_topics(),
        {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'cirrus-postgres-ha'},
         'data': {'pg_hba.conf': HBA, '10-replication-role.sql': '-- synthetic'}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-postgres'},
         'spec': {'clusterIP': 'None', 'selector': {ROLE: 'primary', **GROUP}, 'ports': [{'name': 'postgres', 'port': 5432}]}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-postgres-members'},
         'spec': {'clusterIP': 'None', 'publishNotReadyAddresses': True, 'selector': dict(GROUP),
                  'ports': [{'name': 'postgres', 'port': 5432}]}},
        pdb('cirrus-postgres', GROUP, minAvailable=1),
        member('cirrus-postgres', seed=True), member('cirrus-postgres-standby', seed=False),
    ]
    return docs


def env_of(docs, name):
    return base.container(docs, name)['env']


def set_env(docs, name, setting, value):
    env = env_of(docs, name)
    env[:] = [e for e in env if e['name'] != setting] + ([{'name': setting, 'value': value}] if value is not None else [])


def find_kind(docs, kind, name):
    return next(d for d in docs if d['kind'] == kind and d['metadata']['name'] == name)


def server_args(docs, name):
    return base.container(docs, name)['args']


def set_arg(docs, name, key, value):
    args = server_args(docs, name)
    index = next(i for i, a in enumerate(args) if a.startswith(f'{key}='))
    args[index] = f'{key}={value}'


class HaRenderCheckTests(unittest.TestCase):
    def problems(self, docs):
        with mock.patch.object(k8s, 'load_manifest', base.unpublished_manifest):
            return k8s.check_manifests(ROOT, docs)

    def assertRejects(self, docs, fragment):
        problems = self.problems(docs)
        self.assertTrue(any(fragment in p for p in problems), problems)

    def mutate(self, change):
        docs = copy.deepcopy(ha_release())
        change(docs)
        return docs

    # --- the good releases ----------------------------------------------------------------

    def test_good_ha_release_passes(self):
        self.assertEqual(self.problems(ha_release()), [])

    def test_x1_release_is_left_to_the_x1_checks(self):
        docs = base.release()
        self.assertEqual(k8s.check_ha_kafka(ROOT, docs), [])
        self.assertEqual(k8s.check_ha_postgres(docs), [])
        self.assertEqual(self.problems(docs), [])

    def test_ha_settings_come_from_ha_data(self):
        data = json.loads((ROOT / k8s.HA_DATA).read_text())['kafka']
        self.assertEqual(k8s.ha_settings(ROOT), (data['replicationFactor'], data['minInsyncReplicas']))
        self.assertEqual(k8s.ha_settings(ROOT), (3, 2))

    def test_chart_ha_defaults_equal_ha_data(self):
        values = (ROOT / k8s.CHART / 'values.yaml').read_text()
        block = values[values.index('\nha:\n'):]
        self.assertIn('\n  enabled: false\n', block)
        self.assertIn('\n    replicationFactor: 3\n', block)
        self.assertIn('\n    minInsyncReplicas: 2\n', block)
        self.assertIn('\n    maxUnavailable: 1\n', block)
        self.assertIn('\n    fenced: []\n', block)

    def test_ha_fixture_is_an_overlay_that_turns_ha_on(self):
        overlay = k8s.ha_overlay(ROOT)
        self.assertIs(overlay['ha']['enabled'], True)
        self.assertNotIn('_comment', overlay)
        self.assertEqual(k8s.ha_overlay(ROOT, {'ha': {'kafka': {'replicas': 2}}})['ha'],
                         {'enabled': True, 'kafka': {'replicas': 2}})

    # --- Kafka: one identity, claim and log dir per broker ----------------------------------

    def test_ordered_start_fails(self):
        self.assertRejects(self.mutate(lambda d: base.find(d, 'cirrus-kafka')['spec'].update(
            podManagementPolicy='OrderedReady')), 'podManagementPolicy must be Parallel')

    def test_fewer_brokers_than_the_replication_factor_fail(self):
        self.assertRejects(self.mutate(lambda d: base.find(d, 'cirrus-kafka')['spec'].update(replicas=2)),
                           '2 brokers, fewer than the replication factor 3')

    def test_a_fixed_node_id_fails(self):
        self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', 'KAFKA_NODE_ID', '1')),
                           'KAFKA_NODE_ID must come from')

    def test_one_advertised_name_for_every_broker_fails(self):
        self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', 'KAFKA_ADVERTISED_LISTENERS',
                                                         BROKERS[0].join(('TLS://', '')))),
                           'each broker must advertise its own pod name')

    def test_pod_name_defined_after_its_use_fails(self):
        def change(docs):
            env = env_of(docs, 'cirrus-kafka')
            env.append(env.pop(0))
        self.assertRejects(self.mutate(change), 'each broker must advertise its own pod name')

    def test_voters_must_be_every_broker(self):
        voters = ','.join(f'{i}@cirrus-kafka-{i}.cirrus-kafka.{NS}.svc.cluster.local:9093' for i in range(2))
        self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', 'KAFKA_CONTROLLER_QUORUM_VOTERS', voters)),
                           'KAFKA_CONTROLLER_QUORUM_VOTERS')
        self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', 'KAFKA_CONTROLLER_QUORUM_VOTERS',
                                                         voters + ',2@localhost:9093')),
                           'KAFKA_CONTROLLER_QUORUM_VOTERS')

    def test_each_broker_log_dir_on_its_own_claim(self):
        # A pod volume naming one existing claim: every broker would write the same log dir.
        def shared(docs):
            spec = base.pod(docs, 'cirrus-kafka')
            spec['volumes'].append({'name': 'shared', 'persistentVolumeClaim': {'claimName': 'kafka-logs'}})
            mount = next(m for m in spec['containers'][0]['volumeMounts'] if m['name'] == 'data')
            mount['name'] = 'shared'
        self.assertRejects(self.mutate(shared), 'is on the claim kafka-logs, which every replica shares')

    def test_ha_log_dir_under_the_image_volume_fails(self):
        # #210: the image's VOLUME /var/lib/kafka/data shadows the claim.
        self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', 'KAFKA_LOG_DIRS', '/var/lib/kafka/data')),
                           'is on the image VOLUME /var/lib/kafka/data')

    def test_standby_data_on_a_shared_claim_fails(self):
        def shared(docs):
            spec = base.pod(docs, 'cirrus-postgres-standby')
            spec['volumes'].append({'name': 'shared', 'persistentVolumeClaim': {'claimName': 'data-cirrus-postgres-0'}})
            next(m for m in spec['containers'][0]['volumeMounts'] if m['name'] == 'data')['name'] = 'shared'
        self.assertRejects(self.mutate(shared), 'cirrus-postgres-standby/postgres: PGDATA /var/lib/postgresql/18/docker '
                                                'is on the claim data-cirrus-postgres-0, which every replica shares')

    # --- Kafka: TLS only, replication, readiness, disruption --------------------------------

    def test_a_plaintext_controller_fails(self):
        # The x1 rule allows plaintext on loopback; with three controllers nothing may be plaintext.
        def change(docs):
            set_env(docs, 'cirrus-kafka', 'KAFKA_LISTENER_SECURITY_PROTOCOL_MAP', 'TLS:SSL,CONTROLLER:PLAINTEXT')
            set_env(docs, 'cirrus-kafka', 'KAFKA_LISTENERS', 'TLS://:9092,CONTROLLER://localhost:9093')
        self.assertRejects(self.mutate(change), 'listener CONTROLLER is PLAINTEXT; with several brokers every listener')

    def test_a_listener_without_a_protocol_fails(self):
        self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', 'KAFKA_LISTENERS',
                                                         'TLS://:9092,CONTROLLER://:9093,EXTRA://:9094')),
                           'listener EXTRA has no security protocol')

    def test_replication_settings_follow_ha_data(self):
        for setting, value in (('KAFKA_DEFAULT_REPLICATION_FACTOR', '1'), ('KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR', '2'),
                               ('KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR', '1'),
                               ('KAFKA_MIN_INSYNC_REPLICAS', '1'), ('KAFKA_TRANSACTION_STATE_LOG_MIN_ISR', '3'),
                               ('KAFKA_MIN_INSYNC_REPLICAS', None)):
            with self.subTest(setting=setting, value=value):
                self.assertRejects(self.mutate(lambda d: set_env(d, 'cirrus-kafka', setting, value)),
                                   f'{setting} is {value}, must be')

    def test_tcp_readiness_is_not_quorum_aware(self):
        self.assertRejects(self.mutate(lambda d: base.container(d, 'cirrus-kafka').update(
            readinessProbe={'tcpSocket': {'port': 'kafka'}})), 'readiness must be quorum-aware')

    def test_anti_affinity_is_preferred_never_required(self):
        def required(docs):
            affinity = base.pod(docs, 'cirrus-kafka')['affinity']['podAntiAffinity']
            affinity['requiredDuringSchedulingIgnoredDuringExecution'] = [
                affinity.pop('preferredDuringSchedulingIgnoredDuringExecution')[0]['podAffinityTerm']]
        docs = self.mutate(required)
        self.assertRejects(docs, 'required pod anti-affinity leaves replicas Pending')
        self.assertRejects(docs, 'needs preferred pod anti-affinity')
        self.assertRejects(self.mutate(lambda d: base.pod(d, 'cirrus-kafka').pop('affinity')),
                           'cirrus-kafka: needs preferred pod anti-affinity')

    def test_governing_service_publishes_brokers_before_ready(self):
        self.assertRejects(self.mutate(lambda d: find_kind(d, 'Service', 'cirrus-kafka')['spec'].pop(
            'publishNotReadyAddresses')), 'must be headless and publishNotReadyAddresses')

    def test_kafka_pdb_rules(self):
        cases = {
            'none': (lambda d: d.remove(find_kind(d, 'PodDisruptionBudget', 'cirrus-kafka')),
                     'cirrus-kafka: 0 PodDisruptionBudgets select its pods'),
            'two': (lambda d: d.append(pdb('extra', {'app.kubernetes.io/name': 'cirrus-kafka'}, maxUnavailable=1)),
                    'cirrus-kafka: 2 PodDisruptionBudgets select its pods'),
            'below minISR': (lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-kafka')['spec'].update(maxUnavailable=2),
                             'keeps 1 of 3 pods, below 2'),
            'blocks all': (lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-kafka')['spec'].update(maxUnavailable=0),
                           'prevents every voluntary eviction of the 3 pods'),
            'minAvailable all': (lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-kafka')['spec'].update(
                {'minAvailable': 3, 'maxUnavailable': None}), 'prevents every voluntary eviction of the 3 pods'),
            'percentage': (lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-kafka')['spec'].update(maxUnavailable='34%'),
                           'needs a whole-number maxUnavailable or minAvailable'),
            'selects another workload': (lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-kafka')['spec'].update(
                selector={'matchLabels': {'app.kubernetes.io/instance': 'cirrus'}}),
                'PodDisruptionBudget cirrus-kafka: also selects'),
        }
        for label, (change, reason) in cases.items():
            with self.subTest(label):
                self.assertRejects(self.mutate(change), reason)

    def test_min_available_two_of_three_passes(self):
        def change(docs):
            find_kind(docs, 'PodDisruptionBudget', 'cirrus-kafka')['spec'] = {
                'minAvailable': 2, 'selector': {'matchLabels': {'app.kubernetes.io/name': 'cirrus-kafka'}}}
        self.assertEqual(self.problems(self.mutate(change)), [])

    # --- Kafka clients and topics ------------------------------------------------------------

    def test_every_client_bootstraps_from_every_broker(self):
        for name, value in (('cirrus-notifications', 'cirrus-kafka:9092'),
                            ('cirrus-attendance-finalizer', ','.join(BROKERS[:2])),
                            ('cirrus-attendance', BOOTSTRAP + ',cirrus-kafka-3.cirrus-kafka.cirrus.svc.cluster.local:9092'),
                            (k8s.TOPICS_JOB, 'cirrus-kafka:9092')):
            setting = 'BOOTSTRAP' if name == k8s.TOPICS_JOB else 'KAFKA_BOOTSTRAP_SERVERS'
            with self.subTest(name=name):
                self.assertRejects(self.mutate(lambda d: set_env(d, name, setting, value)),
                                   f'{name}/', )
                self.assertTrue(any(f'{setting}={value} must list every broker' in p
                                    for p in k8s.check_ha_kafka(ROOT, self.mutate(lambda d: set_env(d, name, setting, value)))))

    def test_keda_accepts_broker_pod_names_only_of_running_brokers(self):
        self.assertEqual(k8s.check_autoscaling_handoff(ha_release(), k8s.load_scaled_object(ROOT)), [])
        bad = BOOTSTRAP + f',cirrus-kafka-3.cirrus-kafka.{NS}.svc.cluster.local:9092'
        found = k8s.check_autoscaling_handoff(self.mutate(lambda d: set_env(d, 'cirrus-recognition',
                                                                            'KAFKA_BOOTSTRAP_SERVERS', bad)),
                                              k8s.load_scaled_object(ROOT))
        self.assertTrue(any('of a rendered Service' in p for p in found), found)
        other = f'cirrus-kafka-0.other.{NS}.svc.cluster.local:9092'
        found = k8s.check_autoscaling_handoff(self.mutate(lambda d: set_env(d, 'cirrus-recognition',
                                                                            'KAFKA_BOOTSTRAP_SERVERS', other)),
                                              k8s.load_scaled_object(ROOT))
        self.assertTrue(found)

    def test_topics_take_the_ha_replication(self):
        def x1_script(docs):
            base.container(docs, k8s.TOPICS_JOB)['args'] = base.container(base.topics(), k8s.TOPICS_JOB)['args']
        docs = self.mutate(x1_script)
        self.assertRejects(docs, 'cirrus-kafka-topics: replication factor must be 3')
        self.assertRejects(docs, "topic config")
        self.assertRejects(docs, 'must reconcile existing topics')

    def test_topic_job_must_reconcile_existing_topics(self):
        def no_alter(docs):
            args = base.container(docs, k8s.TOPICS_JOB)['args']
            args[0] = args[0].replace('--alter --entity-type topics', '--describe --entity-type topics')
        self.assertRejects(self.mutate(no_alter), 'must reconcile existing topics: alter min.insync.replicas=2')

    def test_every_kafka_tool_run_is_tls(self):
        def plain_alter(docs):
            args = base.container(docs, k8s.TOPICS_JOB)['args']
            args[0] = args[0].replace('"$cfg" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties',
                                      '"$cfg" --bootstrap-server "$BOOTSTRAP"')
        self.assertRejects(self.mutate(plain_alter), 'every kafka-topics.sh run must use --command-config')

    # --- PostgreSQL ------------------------------------------------------------------------

    def test_a_member_missing_fails(self):
        docs = [d for d in ha_release() if d['metadata']['name'] != 'cirrus-postgres' or d['kind'] != 'StatefulSet']
        self.assertTrue(any('cirrus-postgres: the HA PostgreSQL member is not rendered' in p
                            for p in k8s.check_ha_postgres(docs)))

    def test_one_pod_per_member(self):
        self.assertRejects(self.mutate(lambda d: base.find(d, 'cirrus-postgres-standby')['spec'].update(replicas=2)),
                           'cirrus-postgres-standby: one pod per member')

    def test_no_template_sets_the_writer_label(self):
        self.assertRejects(self.mutate(lambda d: base.find(d, 'cirrus-postgres')['spec']['template']['metadata'][
            'labels'].update({ROLE: 'primary'})), f'cirrus-postgres: the pod template sets {ROLE}')

    def test_exactly_one_seed(self):
        def both_seed(docs):
            spec = base.pod(docs, 'cirrus-postgres-standby')
            spec['initContainers'] = [i for i in spec['initContainers'] if i['name'] != 'clone-standby']
        self.assertRejects(self.mutate(both_seed), 'PostgreSQL HA: 2 members run initdb on an empty claim')

        def no_seed(docs):
            spec = base.pod(docs, 'cirrus-postgres')
            spec['initContainers'].append(dict(copy.deepcopy(spec['initContainers'][0]), name='clone-standby'))
        self.assertRejects(self.mutate(no_seed), 'PostgreSQL HA: 0 members run initdb on an empty claim')

    def test_server_tls_settings(self):
        self.assertRejects(self.mutate(lambda d: set_arg(d, 'cirrus-postgres', 'ssl', 'off')), 'cirrus-postgres: ssl must be on')
        self.assertRejects(self.mutate(lambda d: set_arg(d, 'cirrus-postgres-standby', 'ssl_key_file', '/tmp/server.key')),
                           'cirrus-postgres-standby: ssl_key_file must be in')

    def test_pg_hba_allows_no_plaintext(self):
        for line in ('host all all all scram-sha-256', 'hostnossl all all all scram-sha-256',
                     'hostssl all all all trust', 'host replication cirrus_replication all md5'):
            def change(docs, line=line):
                find_kind(docs, 'ConfigMap', 'cirrus-postgres-ha')['data']['pg_hba.conf'] = HBA + line + '\n'
            with self.subTest(line):
                self.assertRejects(self.mutate(change), f"pg_hba line {line!r}")

    def test_hba_file_must_be_a_config_map(self):
        self.assertRejects(self.mutate(lambda d: set_arg(d, 'cirrus-postgres', 'hba_file', '/var/lib/postgresql/pg_hba.conf')),
                           'cirrus-postgres: hba_file must be a key of a mounted ConfigMap')

    def test_standby_verifies_the_writer(self):
        for label, value in (('require', CONNINFO.replace('verify-full', 'require')),
                             ('password', CONNINFO + ' password=x'),
                             ('pod name', CONNINFO.replace('host=cirrus-postgres ', 'host=cirrus-postgres-0.cirrus-postgres-members ')),
                             ('no CA', CONNINFO.replace(f'sslrootcert={CA_DIR}/ca.pem', 'sslrootcert=/tmp/ca.pem')),
                             ('passfile on disk', CONNINFO.replace(f'passfile={k8s.CREDENTIAL_FILE_DIR}/pgpass',
                                                                   'passfile=/var/lib/postgresql/.pgpass'))):
            with self.subTest(label):
                self.assertRejects(self.mutate(lambda d: set_arg(d, 'cirrus-postgres-standby', 'primary_conninfo', value)),
                                   'cirrus-postgres-standby: primary_conninfo must reach cirrus-postgres')

    def test_readiness_is_role_aware(self):
        self.assertRejects(self.mutate(lambda d: base.container(d, 'cirrus-postgres').update(
            readinessProbe={'exec': {'command': ['pg_isready', '-h', '127.0.0.1']}})),
            'cirrus-postgres: readiness must be role-aware')

    def test_writer_service_selects_only_the_labelled_pod(self):
        for label, selector in (('no role label', dict(GROUP)), ('standby label', {ROLE: 'standby', **GROUP}),
                                ('one member', {ROLE: 'primary', 'app.kubernetes.io/name': 'cirrus-postgres'})):
            with self.subTest(label):
                self.assertRejects(self.mutate(lambda d: find_kind(d, 'Service', 'cirrus-postgres')['spec'].update(
                    selector=selector)), 'Service cirrus-postgres: must select both members only with')

    def test_postgres_pdb_rules(self):
        self.assertRejects(self.mutate(lambda d: d.remove(find_kind(d, 'PodDisruptionBudget', 'cirrus-postgres'))),
                           'no PodDisruptionBudget selects both members')
        self.assertRejects(self.mutate(lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-postgres')['spec'].update(
            minAvailable=2)), 'prevents every voluntary eviction of the 2 pods')
        self.assertRejects(self.mutate(lambda d: find_kind(d, 'PodDisruptionBudget', 'cirrus-postgres')['spec'].update(
            selector={'matchLabels': {'app.kubernetes.io/name': 'cirrus-postgres'}})),
            'no PodDisruptionBudget selects both members')

    def test_release_jobs_verify_the_writer(self):
        for name in k8s.POSTGRES_JOBS:
            for setting, value in (('PGSSLMODE', 'require'), ('PGSSLMODE', None), ('PGHOST', 'cirrus-postgres-0'),
                                   ('PGSSLROOTCERT', '/tmp/ca.pem')):
                with self.subTest(name=name, setting=setting, value=value):
                    self.assertRejects(self.mutate(lambda d: set_env(d, name, setting, value)),
                                       f'{name}/')

    def test_fencing_one_member_passes_and_both_fails(self):
        self.assertEqual(self.problems(self.mutate(lambda d: base.find(d, 'cirrus-postgres-standby')['spec'].update(
            replicas=0))), [])

        def both(docs):
            for name in k8s.POSTGRES_MEMBERS:
                base.find(docs, name)['spec']['replicas'] = 0
        self.assertRejects(self.mutate(both), 'PostgreSQL HA: both members are fenced')

    # --- the HA window budget -------------------------------------------------------------

    def test_ha_window_with_the_applications_back_is_over_budget(self):
        def back(docs):
            for doc, name, _ in k8s.workloads(docs):
                if doc['kind'] == 'Deployment':
                    doc['spec']['replicas'] = 1
            base.container(docs, 'cirrus-auth')['resources']['limits']['memory'] = '1Gi'
        self.assertRejects(self.mutate(back), 'pool general: memory limits')


class HaRenderDiffTests(unittest.TestCase):
    def test_diff_reports_identical_and_different_renders(self):
        diff = load('ha_render_diff', ROOT / 'scripts/checks/ha_render_diff.py')
        same = {'fixture': (0, 'a', ''), 'release': (0, 'b', '')}
        self.assertEqual(diff.compare(same, dict(same))[0], [])
        problems, report = diff.compare(same, {'fixture': (0, 'a', ''), 'release': (0, 'c', '')})
        self.assertEqual(problems, ['release: the render differs from the baseline'])
        self.assertEqual(len(report), 2)
        problems, _ = diff.compare(same, {'fixture': (1, '', 'boom'), 'release': (0, 'b', '')})
        self.assertTrue(problems[0].startswith('fixture: render failed'), problems)

    def test_diff_takes_every_input_of_the_render_from_the_baseline(self):
        diff = load('ha_render_diff', ROOT / 'scripts/checks/ha_render_diff.py')
        for path in (k8s.CHART, k8s.VALUES, k8s.MANIFEST, k8s.CONVERTER):
            self.assertIn(path, diff.PATHS)

    @unittest.skipUnless(os.environ.get('CIRRUS_HA_BASELINE_REF') and shutil.which('docker') and shutil.which('git'),
                         'set CIRRUS_HA_BASELINE_REF (with Docker and git) for the byte-for-byte baseline render')
    def test_off_render_equals_the_baseline(self):
        diff = load('ha_render_diff', ROOT / 'scripts/checks/ha_render_diff.py')
        argv = ['--baseline', os.environ['CIRRUS_HA_BASELINE_REF']]
        if os.environ.get('CIRRUS_HA_BASELINE_WORK'):
            argv += ['--work', os.environ['CIRRUS_HA_BASELINE_WORK']]
        self.assertEqual(diff.main(argv), 0)


class HaSelfTestTableTests(unittest.TestCase):
    def test_every_ha_mutation_names_its_stage_and_reason(self):
        labels = [label for label, *_ in k8s.HA_MUTATIONS]
        self.assertEqual(len(labels), len(set(labels)))
        for label, stage, reason, change in k8s.HA_MUTATIONS:
            self.assertIn(stage, ('helm', 'check'), label)
            self.assertTrue(reason and change, label)

    def test_off_values_are_valid_and_change_every_ha_knob(self):
        off = k8s.HA_OFF_VALUES['ha']
        self.assertIs(off['enabled'], False)
        values = (ROOT / k8s.CHART / 'values.yaml').read_text()
        for key in ('replicationFactor', 'minInsyncReplicas', 'maxUnavailable', 'heapOpts', 'probeHeapOpts'):
            self.assertIn(key, off['kafka'])
            self.assertIn(f'    {key}:', values)
        for key in ('seed', 'fenced', 'replicationUser', 'walKeepSize'):
            self.assertIn(key, off['postgres'])


if __name__ == '__main__':
    unittest.main()
