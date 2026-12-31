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
CA_DIR = k8s.POSTGRES_CA_DIR
WRITER_SELECTOR = {'app.kubernetes.io/name': 'cirrus-postgres', 'app.kubernetes.io/instance': 'cirrus'}
WRITER_GUARD = ('set -eu\nif [ -f "$PGDATA/standby.signal" ]; then\n  echo "declared the writer but holds '
                'standby.signal: promote it first" >&2\n  exit 1\nfi\n')
CLONE = ('set -eu\nif [ -s "$PGDATA/PG_VERSION" ]; then\n  if [ ! -f "$PGDATA/standby.signal" ]; then\n'
         '    echo "a former writer\'s data: rebuild it" >&2\n    exit 1\n  fi\n  exit 0\nfi\n'
         'until pg_basebackup -D "$clone" -X stream -d "$CONNINFO"; do sleep 10; done\ntouch "$clone/standby.signal"\n')
WRITER_READY = 'query="SELECT NOT pg_is_in_recovery()"\n[ "$(psql -X -At -c "$query")" = t ]'
STANDBY_READY = ('query="SELECT pg_is_in_recovery() AND EXISTS (SELECT 1 FROM pg_stat_wal_receiver '
                 "WHERE status = 'streaming')\"\n[ \"$(psql -X -At -c \"$query\")\" = t ]")
LOGIN_SQL = ("SELECT format('CREATE ROLE %I', :'role') WHERE NOT EXISTS (...) \\gexec\n"
             "SELECT ... FROM pg_roles WHERE rolname = :'role' AND rolsuper \\gexec\n"
             "SELECT ... WHERE EXISTS (SELECT 1 FROM pg_auth_members ...) \\gexec\n"
             "SELECT format('ALTER ROLE %I WITH LOGIN REPLICATION NOSUPERUSER NOCREATEDB ...', :'role') \\gexec\n")
LOGIN_SCRIPT = ('set -eu\npsql -X -q -1 -v ON_ERROR_STOP=1 -v role=cirrus_replication -v limit=4 '
                '-f /etc/cirrus/postgres-ha/replication-login.sql\npw=$(cat /run/cirrus/secrets/postgres_replication_password)\n'
                "printf '%s\\n%s\\n' \"$pw\" \"$pw\" | psql -X -q -v ON_ERROR_STOP=1 -c '\\password cirrus_replication'\n")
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


def member(name, writer):
    """One PostgreSQL member as postgres-ha.yaml renders it: the declared writer, or the standby."""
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
    doc['spec']['serviceName'] = 'cirrus-postgres'
    spec = doc['spec']['template']['spec']
    spec['affinity'] = preferred_anti_affinity(GROUP)
    main = spec['containers'][0]
    credential_dir = k8s.CREDENTIAL_FILE_DIR
    main['args'] = ['postgres', '-c', 'ssl=on', '-c', f'ssl_cert_file={credential_dir}/postgres_tls_cert',
                    '-c', f'ssl_key_file={credential_dir}/postgres_tls_key', '-c', 'hba_file=/etc/cirrus/postgres/pg_hba.conf',
                    '-c', f'primary_conninfo={CONNINFO} application_name={name}']
    main['readinessProbe'] = {'exec': {'command': ['sh', '-c', WRITER_READY if writer else STANDBY_READY]}}
    main['volumeMounts'] += [{'name': 'postgres-ca', 'mountPath': CA_DIR, 'readOnly': True},
                             {'name': 'ha-config', 'mountPath': '/etc/cirrus/postgres', 'readOnly': True}]
    spec['volumes'] += [
        {'name': 'postgres-ca', 'configMap': {'name': 'cirrus-postgres-ca', 'items': [{'key': 'ca.pem', 'path': 'ca.pem'}]}},
        {'name': 'ha-config', 'configMap': {'name': 'cirrus-postgres-ha',
                                            'items': [{'key': 'pg_hba.conf', 'path': 'pg_hba.conf'}]}}]
    guard = copy.deepcopy(main)
    guard.update(name='writer-guard' if writer else 'clone-standby', command=['sh', '-c', WRITER_GUARD if writer else CLONE],
                 env=[{'name': 'PGDATA', 'value': '/var/lib/postgresql/18/docker'}])
    guard['resources']['limits']['memory'] = '32Mi'
    guard.pop('readinessProbe')
    guard.pop('args')
    spec['initContainers'].append(guard)
    return doc


def replication_login_job():
    """cirrus-postgres-replication-login as jobs.yaml renders it with ha.enabled."""
    job = base.workload(k8s.REPLICATION_LOGIN_JOB, base.POSTGRES, 'general', kind='Job', memory='128Mi',
                        container='login')
    del job['spec']['replicas']
    job['metadata']['annotations'] = {'helm.sh/hook-weight': '0'}
    base.with_secret_files(job, {'POSTGRES_REPLICATION_PASSWORD': 'cirrus-postgres-replication'}, env=False)
    job['spec']['template']['spec']['initContainers'][0]['resources']['limits']['memory'] = '32Mi'
    with_postgres_ca(job)
    main = job['spec']['template']['spec']['containers'][0]
    main['command'] = ['sh', '-c', LOGIN_SCRIPT]
    main['volumeMounts'].append({'name': 'ha-sql', 'mountPath': '/etc/cirrus/postgres-ha', 'readOnly': True})
    job['spec']['template']['spec']['volumes'].append(
        {'name': 'ha-sql', 'configMap': {'name': 'cirrus-postgres-ha',
                                         'items': [{'key': 'replication-login.sql', 'path': 'replication-login.sql'}]}})
    return job


def with_client_ca(doc):
    """An HA PostgreSQL client: the members' CA at POSTGRES_CA_DIR (services.yaml)."""
    spec = doc['spec']['template']['spec']
    spec['containers'][0].setdefault('volumeMounts', []).append({'name': 'postgres-ca', 'mountPath': CA_DIR, 'readOnly': True})
    spec['volumes'].append({'name': 'postgres-ca', 'configMap': {'name': 'cirrus-postgres-ca', 'defaultMode': 292,
                                                                 'items': [{'key': 'ca.pem', 'path': 'ca.pem'}]}})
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
                     + '; summary=$("$bin" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties '
                     "--describe); rf=$(printf '%s' \"$summary\" | sed -n 's/.*ReplicationFactor: *//p'); "
                     '"$cfg" --bootstrap-server "$BOOTSTRAP" --command-config /tmp/client.properties '
                     '--alter --entity-type topics --entity-name "$name" --add-config "min.insync.replicas=2"')]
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
        elif name in {workload for workload, _ in k8s.ROLE_LOGINS.values()}:
            with_client_ca(doc)
        docs.append(set_bootstrap(doc))
    docs += [
        ha_kafka_service(), ha_broker(),
        pdb('cirrus-kafka', {'app.kubernetes.io/name': 'cirrus-kafka', 'app.kubernetes.io/instance': 'cirrus'},
            maxUnavailable=1),
        *ha_topics(),
        {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'cirrus-postgres-ha'},
         'data': {'pg_hba.conf': HBA, 'replication-login.sql': LOGIN_SQL}},
        {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cirrus-postgres'},
         'spec': {'clusterIP': 'None', 'selector': dict(WRITER_SELECTOR), 'ports': [{'name': 'postgres', 'port': 5432}]}},
        pdb('cirrus-postgres', GROUP, minAvailable=1),
        member('cirrus-postgres', writer=True), member('cirrus-postgres-standby', writer=False),
        replication_login_job(),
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

    def test_topic_job_checks_the_replication_factor_before_any_change(self):
        def alter_first(docs):
            args = base.container(docs, k8s.TOPICS_JOB)['args']
            head, _, rest = args[0].partition('; summary=')
            check, _, alter = rest.partition('; "$cfg"')
            args[0] = head + '; "$cfg"' + alter + '; summary=' + check
        self.assertRejects(self.mutate(alter_first), 'must require the replication factor before it alters a topic')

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

    # The declared writer (#212 review: no manually applied label, no two writers) ----------

    def test_the_writer_service_selects_exactly_the_declared_writer(self):
        for label, selector in (('both members', dict(GROUP)),
                                ('no member', {'app.kubernetes.io/name': 'cirrus-postgres-0'}),
                                ('a label nobody sets', {'cirrus.nine11.tech/postgres-role': 'primary', **GROUP})):
            with self.subTest(label):
                self.assertRejects(self.mutate(lambda d: find_kind(d, 'Service', 'cirrus-postgres')['spec'].update(
                    selector=selector)), 'Service cirrus-postgres: must select exactly one member')

    def test_after_a_promotion_the_standby_member_is_the_writer(self):
        def promoted(docs):
            for name, writer in (('cirrus-postgres', False), ('cirrus-postgres-standby', True)):
                docs[docs.index(base.find(docs, name))] = member(name, writer=writer)
            find_kind(docs, 'Service', 'cirrus-postgres')['spec']['selector'] = {
                **WRITER_SELECTOR, 'app.kubernetes.io/name': 'cirrus-postgres-standby'}
        self.assertEqual(self.problems(self.mutate(promoted)), [])

    def test_the_writer_must_refuse_a_standby_s_data(self):
        def no_guard(docs):
            spec = base.pod(docs, 'cirrus-postgres')
            spec['initContainers'] = [i for i in spec['initContainers'] if i['name'] != 'writer-guard']
        self.assertRejects(self.mutate(no_guard), "cirrus-postgres: the declared writer must refuse to start")

        def cloning_writer(docs):
            base.pod(docs, 'cirrus-postgres')['initContainers'][-1].update(name='clone-standby')
        self.assertRejects(self.mutate(cloning_writer), "cirrus-postgres: the declared writer must refuse to start")

    def test_the_standby_must_refuse_a_former_writer_s_data(self):
        def accepts(docs):
            clone = base.pod(docs, 'cirrus-postgres-standby')['initContainers'][-1]
            clone['command'][-1] = clone['command'][-1].replace('if [ ! -f "$PGDATA/standby.signal" ]', 'if false')
        self.assertRejects(self.mutate(accepts), 'cirrus-postgres-standby: not the writer, so it must clone')

        def initdb(docs):
            clone = base.pod(docs, 'cirrus-postgres-standby')['initContainers'][-1]
            clone['command'][-1] += 'initdb -D "$PGDATA"\n'
        self.assertRejects(self.mutate(initdb), 'cirrus-postgres-standby: not the writer, so it must clone')

        def second_guard(docs):
            base.pod(docs, 'cirrus-postgres-standby')['initContainers'][-1].update(
                name='writer-guard', command=['sh', '-c', WRITER_GUARD])
        self.assertRejects(self.mutate(second_guard), 'cirrus-postgres-standby: not the writer, so it must clone')

    def test_no_initdb_scripts(self):
        self.assertRejects(self.mutate(lambda d: base.container(d, 'cirrus-postgres')['volumeMounts'].append(
            {'name': 'ha-config', 'mountPath': '/docker-entrypoint-initdb.d'})), 'cirrus-postgres: no initdb scripts')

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

    def test_readiness_follows_the_declared_role(self):
        self.assertRejects(self.mutate(lambda d: base.container(d, 'cirrus-postgres').update(
            readinessProbe={'exec': {'command': ['pg_isready', '-h', '127.0.0.1']}})),
            'cirrus-postgres: the declared writer must be ready only out of recovery')
        self.assertRejects(self.mutate(lambda d: base.container(d, 'cirrus-postgres').update(
            readinessProbe={'exec': {'command': ['sh', '-c', STANDBY_READY]}})),
            'cirrus-postgres: the declared writer must be ready only out of recovery')
        self.assertRejects(self.mutate(lambda d: base.container(d, 'cirrus-postgres-standby').update(
            readinessProbe={'exec': {'command': ['sh', '-c', WRITER_READY]}})),
            'cirrus-postgres-standby: a standby must be ready only while in recovery and streaming')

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

    def test_a_fenced_writer_renders_no_postgres_job(self):
        def fenced(docs):
            base.find(docs, 'cirrus-postgres')['spec']['replicas'] = 0
        self.assertRejects(self.mutate(fenced), 'PostgreSQL HA: the writer cirrus-postgres is fenced')

        def fenced_without_jobs(docs):
            fenced(docs)
            docs[:] = [d for d in docs if d['metadata']['name'] not in k8s.POSTGRES_JOBS]
        self.assertEqual(self.problems(self.mutate(fenced_without_jobs)), [])

    # --- the replication login on fresh and existing (x1) data -----------------------------

    def test_the_replication_login_job_is_required(self):
        self.assertRejects(self.mutate(lambda d: d.remove(base.find(d, k8s.REPLICATION_LOGIN_JOB))),
                           f'{k8s.REPLICATION_LOGIN_JOB} must provision the replication login')

    def test_the_replication_password_never_reaches_sql(self):
        def in_sql(docs):
            main = base.container(docs, k8s.REPLICATION_LOGIN_JOB)
            main['command'][-1] = main['command'][-1].replace(
                "-c '\\password cirrus_replication'", '-c "ALTER ROLE cirrus_replication PASSWORD \'$pw\'"')
        self.assertRejects(self.mutate(in_sql), 'set the password with psql \\password only')

    def test_the_replication_login_sql_keeps_its_refusals(self):
        for rule in ('rolsuper', 'pg_auth_members', 'CREATE ROLE'):
            def drop(docs, rule=rule):
                data = find_kind(docs, 'ConfigMap', 'cirrus-postgres-ha')['data']
                data['replication-login.sql'] = '\n'.join(
                    line for line in data['replication-login.sql'].splitlines() if rule not in line)
            with self.subTest(rule):
                self.assertRejects(self.mutate(drop), f'replication-login.sql must keep {rule!r}')

    def test_the_replication_login_is_not_a_service_role(self):
        def service_role(docs):
            for name in k8s.POSTGRES_MEMBERS:
                set_arg(docs, name, 'primary_conninfo', CONNINFO.replace('user=cirrus_replication', 'user=attendance_api'))
        self.assertRejects(self.mutate(service_role), 'the replication login attendance_api is a service role')

    # --- PostgreSQL clients verify the writer ------------------------------------------------

    def test_every_postgres_client_mounts_the_members_ca(self):
        for name in sorted({workload for workload, _ in k8s.ROLE_LOGINS.values()}):
            def no_ca(docs, name=name):
                spec = base.pod(docs, name)
                spec['containers'][0]['volumeMounts'] = [m for m in spec['containers'][0]['volumeMounts']
                                                         if m['name'] != 'postgres-ca']
            with self.subTest(name):
                self.assertRejects(self.mutate(no_ca), f'{name}/app: a PostgreSQL client in HA mode must mount')

        def other_ca(docs):
            volume = next(v for v in base.pod(docs, 'cirrus-attendance-finalizer')['volumes'] if v['name'] == 'postgres-ca')
            volume['configMap']['name'] = 'cirrus-other-ca'
        self.assertRejects(self.mutate(other_ca), 'cirrus-attendance-finalizer/app: a PostgreSQL client in HA mode')

    def test_the_finalizer_takes_the_ca_only_in_ha_mode(self):
        self.assertEqual([p for p in self.problems(ha_release()) if 'cirrus-attendance-finalizer' in p], [])
        docs = base.release()
        with_client_ca(base.find(docs, 'cirrus-attendance-finalizer'))
        self.assertTrue(any('cirrus-attendance-finalizer: volume "postgres-ca" is not one of its own' in p
                            for p in k8s.check_split(docs)), k8s.check_split(docs))

    # --- from the x1 release (#212 review: immutable StatefulSet fields) ----------------------

    def x1_and_ha(self):
        x1 = base.release()
        ha = ha_release()
        for doc in (base.find(ha, 'cirrus-postgres'), base.find(x1, 'cirrus-postgres')):
            doc['spec']['serviceName'] = 'cirrus-postgres'
        base.find(x1, 'cirrus-postgres')['spec']['selector'] = copy.deepcopy(
            base.find(ha, 'cirrus-postgres')['spec']['selector'])
        base.find(ha, 'cirrus-kafka')['spec']['volumeClaimTemplates'][0]['metadata']['name'] = 'kraft'
        return x1, ha

    def test_x1_to_ha_keeps_postgres_in_place_and_kafka_off_the_x1_claim(self):
        x1, ha = self.x1_and_ha()
        self.assertEqual(k8s.check_ha_transition(x1, ha), [])

    def test_an_immutable_postgres_field_change_is_refused(self):
        for field_name, value in (('serviceName', 'cirrus-postgres-members'), ('podManagementPolicy', 'Parallel'),
                                  ('selector', {'matchLabels': {'app.kubernetes.io/name': 'other'}})):
            x1, ha = self.x1_and_ha()
            base.find(ha, 'cirrus-postgres')['spec'][field_name] = value
            with self.subTest(field_name):
                self.assertTrue(any(f'cirrus-postgres: {field_name} differs from the x1 StatefulSet' in p
                                    for p in k8s.check_ha_transition(x1, ha)))
        x1, ha = self.x1_and_ha()
        base.find(ha, 'cirrus-postgres')['spec']['volumeClaimTemplates'][0]['spec']['resources']['requests']['storage'] = '9Gi'
        self.assertTrue(any('cirrus-postgres: volumeClaimTemplates differs' in p for p in k8s.check_ha_transition(x1, ha)))

    def test_ha_brokers_never_take_the_x1_claim(self):
        x1, ha = self.x1_and_ha()
        base.find(ha, 'cirrus-kafka')['spec']['volumeClaimTemplates'][0]['metadata']['name'] = 'data'
        self.assertTrue(any("cirrus-kafka: replaced for HA, so its claim templates must differ" in p
                            for p in k8s.check_ha_transition(x1, ha)))

    def test_the_kafka_template_refuses_a_live_x1_statefulset(self):
        text = (ROOT / k8s.CHART / 'templates/kafka-ha.yaml').read_text()
        guard = text[text.index('lookup "apps/v1" "StatefulSet"'):text.index('{{- $voters := list }}')]
        for rule in ('podManagementPolicy', '"Parallel"', '"kraft"', 'fail "ha.kafka: the x1 StatefulSet'):
            self.assertIn(rule, guard)
        self.assertLess(text.index('fail "ha.kafka: the x1 StatefulSet'), text.index('kind: StatefulSet'))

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


class HaPostgresLiveTests(unittest.TestCase):
    """scripts/checks/ha_postgres_live.py: the helpers here, the run itself only when asked (Docker)."""

    def live(self):
        return load('ha_postgres_live', ROOT / 'scripts/checks/ha_postgres_live.py')

    def test_values_reach_sh_unchanged(self):
        live = self.live()
        for value in ("plain", "it's", "a b\tc", "$(id) `id` \\ \"q\"", ""):
            with self.subTest(value=value):
                out = __import__('subprocess').run(['sh', '-c', f'printf %s {live.shell_quote(value)}'],
                                                   capture_output=True, text=True, check=True).stdout
                self.assertEqual(out, value)

    def test_only_sh_scripts_are_run(self):
        live = self.live()
        self.assertEqual(live.script_of({'name': 'x', 'command': ['sh', '-c', 'echo ok']}), 'echo ok')
        with self.assertRaises(live.Failure):
            live.script_of({'name': 'x', 'command': ['python3', '-c', 'pass']})

    def test_a_secret_reference_needs_a_given_value(self):
        live = self.live()
        container = {'name': 'x', 'env': [{'name': 'A', 'value': '1'},
                                          {'name': 'B', 'valueFrom': {'secretKeyRef': {'name': 's', 'key': 'k'}}}]}
        self.assertEqual(live.env_of(container, {'B': 'given'}), {'A': '1', 'B': 'given'})
        with self.assertRaises(live.Failure):
            live.env_of(container, {})

    @unittest.skipUnless(os.environ.get('CIRRUS_HA_POSTGRES_LIVE') == '1' and shutil.which('docker'),
                         'set CIRRUS_HA_POSTGRES_LIVE=1 (Docker, the pinned postgres image on disk): make ha-postgres-live')
    def test_the_rendered_scripts_against_the_pinned_image(self):
        self.assertEqual(self.live().main(), 0)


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
        for key in ('writer', 'fenced', 'replicationUser', 'walKeepSize', 'confirmWriterChange'):
            self.assertIn(key, off['postgres'])


class WriterChangeTests(unittest.TestCase):
    """#212 review: after a failover, values that lose the promoted writer must not start the former
    writer's stale data as the writer. The helper's cases run in the pinned helm image (make
    k8s-render, k8s_render.py --ha); here the call in postgres-ha.yaml and the case table."""

    def template(self):
        return (ROOT / k8s.CHART / 'templates/postgres-ha.yaml').read_text()

    def test_postgres_ha_calls_the_guard_with_the_live_service_before_any_object(self):
        self.assertEqual(k8s.writer_guard_call_problems(self.template()), [])
        self.assertIn('lookup "v1" "Service" $.Release.Namespace "cirrus-postgres"', k8s.WRITER_GUARD_CALL)

    def test_a_template_without_the_call_is_refused(self):
        text = self.template()
        for label, broken in (
                ('removed', text.replace(k8s.WRITER_GUARD_CALL + '\n', '')),
                ('in a comment', text.replace(k8s.WRITER_GUARD_CALL, '{{- /* ' + k8s.WRITER_GUARD_CALL[4:-3] + ' */}}')),
                ('without the live Service', text.replace('(lookup "v1" "Service" $.Release.Namespace "cirrus-postgres")',
                                                          '(dict)')),
                ('without the confirmation', text.replace('"confirm" $ha.confirmWriterChange', '"confirm" $writer'))):
            with self.subTest(label):
                self.assertNotEqual(text, broken)
                self.assertTrue(any('must call cirrus.postgresWriterChange' in p
                                    for p in k8s.writer_guard_call_problems(broken)))

    def test_the_call_after_the_first_object_is_refused(self):
        text = self.template().replace(k8s.WRITER_GUARD_CALL + '\n', '')
        at = text.index('\n---\n') + len('\n---\n')
        moved = text[:at] + k8s.WRITER_GUARD_CALL + '\n' + text[at:]
        self.assertEqual(k8s.writer_guard_call_problems(moved),
                         ['postgres-ha.yaml must call cirrus.postgresWriterChange before its first object'])

    def x1_template(self):
        return (ROOT / k8s.CHART / 'templates/postgres.yaml').read_text()

    def test_postgres_with_ha_off_calls_its_guard_before_any_object(self):
        # #212 re-review: after a failover, an upgrade that drops the ha block renders postgres.yaml.
        self.assertIn(('postgres.yaml', k8s.WRITER_GUARD_CALL_X1), k8s.WRITER_GUARD_CALLS)
        self.assertEqual(k8s.writer_guard_call_problems(self.x1_template(), 'postgres.yaml',
                                                        k8s.WRITER_GUARD_CALL_X1), [])
        self.assertIn('lookup "v1" "Service" $.Release.Namespace "cirrus-postgres"', k8s.WRITER_GUARD_CALL_X1)
        # Fail closed: no confirmation reaches the HA-off guard.
        self.assertIn('"cirrus.postgresWriterKept"', k8s.WRITER_GUARD_CALL_X1)
        self.assertNotIn('confirm', k8s.WRITER_GUARD_CALL_X1)

    def test_the_ha_off_cases_fail_closed(self):
        off = [(live, confirm, refusal) for _, live, writer, confirm, refusal in k8s.WRITER_CHANGE_CASES
               if writer is None]
        def name(live):
            return live.get('spec', {}).get('selector', {}).get('app.kubernetes.io/name')
        refused = {(name(live), bool(confirm)) for live, confirm, refusal in off if refusal}
        self.assertIn(('cirrus-postgres-standby', False), refused)
        self.assertIn(('cirrus-postgres-standby', True), refused)  # even confirmed
        self.assertIn(('cirrus-postgres', None), {(name(live), r) for live, _, r in off})
        self.assertIn(({}, None), [(live, r) for live, _, r in off])

    def test_postgres_with_ha_off_without_the_call_is_refused(self):
        text = self.x1_template()
        call = k8s.WRITER_GUARD_CALL_X1
        at = text.replace(call + '\n', '').index('\n---\n') + len('\n---\n')
        for label, broken in (
                ('removed', text.replace(call + '\n', '')),
                ('without the live Service', text.replace('(lookup "v1" "Service" $.Release.Namespace "cirrus-postgres")',
                                                          '(dict)')),
                ('after the first object', text.replace(call + '\n', '')[:at] + call + '\n'
                 + text.replace(call + '\n', '')[at:])):
            with self.subTest(label):
                self.assertNotEqual(text, broken)
                problems = k8s.writer_guard_call_problems(broken, 'postgres.yaml', call)
                self.assertTrue(problems and all(p.startswith('postgres.yaml must call') for p in problems), problems)

    def test_the_cases_cover_the_review_case_and_both_directions(self):
        cases = {label: (live, writer, confirm, refusal) for label, live, writer, confirm, refusal
                 in k8s.WRITER_CHANGE_CASES}
        self.assertEqual(len(cases), len(k8s.WRITER_CHANGE_CASES))
        live, writer, confirm, refusal = cases['the review case: values that lost the promoted writer']
        self.assertEqual((live['spec']['selector']['app.kubernetes.io/name'], writer, confirm),
                         ('cirrus-postgres-standby', 'cirrus-postgres', ''))
        self.assertIn('as the writer, but these values declare cirrus-postgres', refusal)
        accepted = {(service.get('spec', {}).get('selector', {}).get('app.kubernetes.io/name'), w)
                    for service, w, c, r in cases.values() if r is None and c}
        self.assertIn(('cirrus-postgres', 'cirrus-postgres-standby'), accepted)
        self.assertIn(('cirrus-postgres-standby', 'cirrus-postgres'), accepted)
        refused = [r for *_, r in cases.values() if r]
        self.assertTrue(any('does not change' in r for r in refused))
        self.assertTrue(any('selects no member' in r for r in refused))

    def test_every_refusal_text_is_one_the_helper_can_print(self):
        helper = (ROOT / k8s.CHART / 'templates/_helpers.tpl').read_text()
        for fixed in ('as the writer, but these values declare', 'but the writer does not change',
                      'selects no member by app.kubernetes.io/name', 'as the writer, but HA is off'):
            self.assertIn(fixed, helper)

    def test_the_confirmation_values_match_the_schema(self):
        schema = json.loads((ROOT / k8s.CHART / 'values.schema.json').read_text())
        allowed = schema['properties']['ha']['properties']['postgres']['properties']['confirmWriterChange']['enum']
        for _, _, _, confirm, _ in k8s.WRITER_CHANGE_CASES:
            self.assertIn(confirm, allowed)
        self.assertEqual(set(allowed), {'', 'cirrus-postgres to cirrus-postgres-standby',
                                        'cirrus-postgres-standby to cirrus-postgres'})

    @unittest.skipUnless(shutil.which('docker') and os.environ.get('CIRRUS_K8S_RENDER_DOCKER') == '1',
                         'set CIRRUS_K8S_RENDER_DOCKER=1 (Docker, the pinned helm image): make k8s-render runs it')
    def test_the_helper_on_every_case_in_the_pinned_helm_image(self):
        self.assertEqual(k8s.writer_change_problems(ROOT), [])


if __name__ == '__main__':
    unittest.main()
