"""S03-11: lint, render and check the Kubernetes release chart. Python 3.12+, standard library.

    python3 scripts/checks/k8s_render.py [--values FILE] [--release] [--ha] [--self-test]

Runs the helm pinned in infrastructure/versions.toml in a container (no network, read-only
mount): `helm lint --strict` and `helm template` with the fixture values, then the helper chart
scripts/checks/k8s_yaml2json turns the rendered YAML into JSON, so no YAML library is needed.
The manifests are then checked:

  images     every container image is name:tag@sha256:<digest> and listed in versions.toml
             (a "tbd" placeholder is accepted, except with --release); with --release, every
             CIRRUS image is ghcr.io/nine11-tech/cirrus-<name> (release_registry.py)
  resources  every container has CPU and memory requests and limits
  security   non-root, no privilege escalation, all capabilities dropped, read-only root
             filesystem (Kafka is the one reviewed exception), seccomp RuntimeDefault, no host
             namespaces or hostPath, no Kubernetes API credential mounted
  secrets    no Secret object is rendered; credentials come only from secretKeyRef or as a
             file: a Secret volume is mounted only in an init container, which copies it into
             a read-only, in-memory /run/cirrus/secrets for the service; no other plain env
             value has a credential-like name; tracked fixtures hold no Secret
  settings   the auth, students, attendance, attendance-finalizer, notifications,
             recognition and recognition-api containers run their entry point
             (SERVICE_COMMANDS) and get every setting their entry points and Keystone
             factories read at startup
             (SERVICE_SETTINGS), with the values or shape they require (SETTING_VALUES,
             SETTING_RULES), and none they refuse (FORBIDDEN_SETTINGS); each file the code
             reads as private (owner-only, no symlink) is a credentialFiles copy, never a
             ConfigMap or a plain path (PRIVATE_FILES)
  postgres   S03-22 single-instance TLS: SCRAM over TLS, an owner-only server key copy,
             and the same read-only CA on each DSN client and both verify-full Jobs
  probes     auth, students and attendance are ready on GET /healthz with a timeout above
             the services' 5 s database and socket timeouts, and have no liveness probe
             (HEALTH_PROBES)
  gateway    attendance reaches Students and Recognition, and the Recognition read API reaches
             Attendance, at https://<one literal IP>/api/v1/... (gateway.floatingIp, the same
             IP across the release), verified against the gateway CA ConfigMap (GATEWAY_CA)
  split      attendance-finalizer (S03-24) gets exactly its own settings and mounts and nothing
             else (EXACT_SETTINGS), one replica, no port; a role's DSN Secret is mounted only by
             its own workload, so the HTTP API never holds the finalizer login
  model      the recognition worker's CIRRUS_RECOGNITION_MODEL_CACHE is a read-only mount of a
             read-only PersistentVolumeClaim, not an empty or writable volume
  web        teacher-web (S03-24) is static files only: one container, no setting, no
             credential, no Secret or ConfigMap volume; the image's user, port and readiness
             path (scripts/checks/web_image.py), and a Service for the gateway
  topics     the Kafka topic Job creates exactly the S02-11 catalogue (topics.json): each
             topic and its DLQ with their partitions, the replication factor and the config
  roles      the database roles Job sets exactly the roles in database/roles/, each from the
             DSN Secret its service mounts, and runs after the migrations; each service reads
             its DSN from its credential-file copy only (never a ConfigMap, secretEnv or env)
  autoscale  the S03-13 ScaledObject's target exists, has requests = limits = its per-pod
             budget, and names a fully qualified Kafka address of a rendered Service; placement
             budgets the target at maxReplicaCount
  placement  each workload is on the pool of the VM the architecture plan gives it, and each
             pool's limits fit its VM, counting the capacity reservations; every plan
             component on a worker is rendered or reserved
  ha         S03-23, the opt-in HA tier (--ha renders it): every broker its own node ID, name, claim
             and log dir; TLS on every listener; quorum-aware readiness; replication factor and
             min.insync.replicas from ha-data; one PDB that keeps min.insync.replicas; preferred
             anti-affinity; every client bootstraps from all brokers; the topic Job reconciles.
             PostgreSQL: two members; the writer Service selects the declared writer only, which
             alone may initdb, refuses a standby's data and is ready only out of recovery; the
             other clones it, refuses a former writer's data and is ready only while streaming;
             TLS-only pg_hba, a verified replication link, one PDB; Jobs that verify the writer,
             not rendered while it is fenced; a replication login Job for fresh and x1 data;
             every PostgreSQL client mounts the CA. From x1: each StatefulSet keeps its immutable
             fields, or is replaced on claims that are not x1's (Kafka). A writer change on a
             live cluster needs ha.postgres.confirmWriterChange, and with HA off is always
             refused: the helpers postgres-ha.yaml and postgres.yaml call with the live Service
             are run on WRITER_CHANGE_CASES (--ha and --self-test)

--self-test renders bad copies of the fixture (one override each) and passes only if every
copy is rejected by the expected stage: helm (schema or template) or this check. It does the same
for the HA overlay (HA_ACCEPTED must pass, HA_MUTATIONS must fail) and checks that with ha off the
render does not depend on ha.* values. It then runs the release values self-test (release_values.py).
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import web_image  # noqa: E402
import release_registry  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CHART = 'infrastructure/kubernetes/charts/cirrus'
FIXTURES = 'infrastructure/kubernetes/fixtures'
VALUES = f'{FIXTURES}/values-fixture.yaml'
# S03-23 (#60): the opt-in HA overlay, applied on top of VALUES. JSON, so this check reads it
# without a YAML library and helm reads it as YAML.
HA_VALUES = f'{FIXTURES}/values-ha.yaml'
# The S03-19 HA settings (JSON): replicationFactor and minInsyncReplicas the HA chart must use.
HA_DATA = 'infrastructure/kubernetes/ha-data/values.yaml'
CONVERTER = 'scripts/checks/k8s_yaml2json'
# S03-23 (#212 review): runs the chart's cirrus.postgresWriterChange helper on WRITER_CHANGE_CASES.
WRITER_PROBE = 'scripts/checks/k8s_writer_probe'
MANIFEST = 'infrastructure/versions.toml'
PLAN = 'infrastructure/architecture/single-host-plan.json'
TOPICS = 'infrastructure/kafka/topics.json'
ROLES_DIR = 'database/roles'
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
    'cirrus-database-roles': 'general',   # release Job, next to PostgreSQL
    'cirrus-attendance-finalizer': 'general',  # Attendance's outbox dispatcher, next to it
    'cirrus-postgres-standby': 'general',  # S03-23 HA only: PostgreSQL's second member
    'cirrus-postgres-replication-login': 'general',  # S03-23 HA only: release Job, next to PostgreSQL
}
ROLES_JOB = 'cirrus-database-roles'
# The database role each service logs in as, and the setting naming its DSN file.
ROLE_LOGINS = {
    'attendance_api': ('cirrus-attendance', 'CIRRUS_DATABASE_DSN_FILE'),
    'attendance_finalizer': ('cirrus-attendance-finalizer', 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE'),
    'notifications_worker': ('cirrus-notifications', 'CIRRUS_NOTIFICATIONS_DSN_FILE'),
    'recognition_worker': ('cirrus-recognition', 'CIRRUS_RECOGNITION_DSN_FILE'),
    'recognition_api': ('cirrus-recognition-api', 'CIRRUS_RECOGNITION_DSN_FILE'),
    'students_api': ('cirrus-students', 'CIRRUS_STUDENTS_DSN_FILE'),
}
# Roles whose workload the chart does not run yet: the Job still sets them, from this Secret,
# so the DSN Secret exists when the workload lands. None now: Students (#203) and the
# Attendance finalizer (#205) both run.
JOB_ONLY_LOGINS = {}
RESERVATIONS = 'cirrus-capacity-reservations'
TEACHER_WEB = 'cirrus-teacher-web'
TOPICS_JOB = 'cirrus-kafka-topics'
TIMEOUT = int(os.environ.get('CIRRUS_CI_CHECK_TIMEOUT', '900'))

IMAGE_REF = re.compile(r'^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]+@sha256:[0-9a-f]{64}$')
CREDENTIAL_NAME = re.compile(r'password|passwd|secret|token|credential|api_?key|private_?key', re.I)
WORKLOADS = {'Deployment', 'StatefulSet', 'DaemonSet', 'Job', 'CronJob', 'ReplicaSet', 'Pod'}
# Reviewed exception: the apache/kafka start script writes its generated config under /opt/kafka.
WRITABLE_ROOT = {('cirrus-kafka', 'kafka')}
# Where each StatefulSet keeps its data: (setting, the image's default when the setting is unset,
# the VOLUMEs the pinned image declares, from `crictl inspecti` of the digests in versions.toml;
# recheck them when a digest changes). containerd mounts an image VOLUME at its path unless a pod
# volume is mounted exactly there, so data under such a VOLUME but outside that mount is lost at
# every restart (#58 rehearsal: Kafka lost all topics).
DATA_DIRS = {
    ('cirrus-kafka', 'kafka'): ('KAFKA_LOG_DIRS', None,
                                ('/etc/kafka/secrets', '/mnt/shared/config', '/var/lib/kafka/data')),
    ('cirrus-postgres', 'postgres'): ('PGDATA', '/var/lib/postgresql/18/docker', ('/var/lib/postgresql',)),
    ('cirrus-postgres-standby', 'postgres'): ('PGDATA', '/var/lib/postgresql/18/docker', ('/var/lib/postgresql',)),
}
# credentialFiles: where a service reads its credential copies (see values.yaml).
CREDENTIAL_FILE_DIR = '/run/cirrus/secrets'
# Settings the runnable services read at startup, besides the optional CIRRUS_SAIO_REHEARSAL
# and CIRRUS_RECOGNITION_FACTORY. tests/test_k8s_render.py compares these with the sources.
SCALED_OBJECT = 'infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml'
# The Keystone validator's settings (services/auth/keystone.py _configured_validator), read
# by the identity factory each service loads: live_attendance_validator for attendance,
# recognition_validator for the read API, students_validator for students
# (services/auth/README.md#keystone-integration). auth_validator gives services no rights and
# reads no service map, and services/startup.py requires the other four (KEYSTONE_SETTINGS there).
SERVICE_MAP_SETTING = 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE'
STARTUP_KEYSTONE_SETTINGS = {
    'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_KEYSTONE_CA_FILE',
    'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE',
}
KEYSTONE_SETTINGS = STARTUP_KEYSTONE_SETTINGS | {SERVICE_MAP_SETTING}
TRIGGER_AUTH = 'infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml'
KAFKA = 'cirrus-kafka'
# Settings that make a workload a Kafka client; each such client must verify the broker (S03-17).
KAFKA_BOOTSTRAP_SETTINGS = ('KAFKA_BOOTSTRAP_SERVERS', 'CIRRUS_KAFKA_BOOTSTRAP')
KAFKA_CA_SETTING = 'CIRRUS_KAFKA_CA_FILE'
LOOPBACK = ('localhost', '127.0.0.1', '[::1]')
TLS_VERSIONS = {'TLSv1.2', 'TLSv1.3'}
SERVICE_SETTINGS = {
    'cirrus-auth': STARTUP_KEYSTONE_SETTINGS | {  # services/auth/__main__.py prepare
        'CIRRUS_AUTH_BIND_HOST', 'CIRRUS_AUTH_PORT',
    },
    'cirrus-students': KEYSTONE_SETTINGS | {  # services/students/__main__.py prepare
        'CIRRUS_STUDENTS_BIND_HOST', 'CIRRUS_STUDENTS_PORT', 'CIRRUS_STUDENTS_PROJECT_ID',
        'CIRRUS_STUDENTS_DSN_FILE',
    },
    # services/attendance/runtime_factory.py attendance_config (runtime_main --mode http). The
    # bind address and port are arguments (SERVICE_COMMANDS), not settings.
    'cirrus-attendance': KEYSTONE_SETTINGS | {
        'CIRRUS_ATTENDANCE_PROJECT_ID', 'CIRRUS_DATABASE_DSN_FILE', 'CIRRUS_MAX_PHOTO_BYTES',
        'CIRRUS_SWIFT_CA_FILE', 'CIRRUS_SWIFT_CONTAINER', 'CIRRUS_SWIFT_CREDENTIAL_FILE',
        'CIRRUS_SWIFT_PROJECT_ID', 'CIRRUS_SWIFT_RETENTION_SECONDS', 'CIRRUS_SWIFT_STORAGE_URL',
        'CIRRUS_UPLOAD_CONCURRENCY', 'KAFKA_BOOTSTRAP_SERVERS',
        'CIRRUS_KAFKA_CA_FILE',  # services/kafka_tls.py (S03-17)
        # Students and Recognition through the gateway (#61, option A), and its CA.
        'CIRRUS_STUDENTS_BASE_URL', 'CIRRUS_RECOGNITION_BASE_URL', 'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE',
        # The service's own Keystone credential (services/auth/service_token.py).
        'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
    },
    # services/attendance/runtime_factory.py finalizer_config (runtime_main --mode outbox).
    'cirrus-attendance-finalizer': {
        'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE', 'KAFKA_BOOTSTRAP_SERVERS', 'CIRRUS_KAFKA_CA_FILE',
    },
    'cirrus-recognition': {  # services/recognition/consumer.py and runtime.py
        'CIRRUS_MAX_PHOTO_BYTES', 'CIRRUS_RECOGNITION_MODEL_CACHE',
        'CIRRUS_RECOGNITION_SIMILARITY_THRESHOLD', 'CIRRUS_SWIFT_CA_FILE', 'CIRRUS_SWIFT_CONTAINER',
        'CIRRUS_SWIFT_CREDENTIAL_FILE', 'CIRRUS_SWIFT_PROJECT_ID', 'CIRRUS_SWIFT_STORAGE_URL',
        'KAFKA_BOOTSTRAP_SERVERS', 'CIRRUS_KAFKA_CA_FILE',  # services/kafka_tls.py (S03-17)
        # Result persistence (docs/decisions/0007-recognition-read-model.md): the consumer
        # opens the store through __main__.results_store(), which reads the DSN file.
        'CIRRUS_RECOGNITION_PERSIST_RESULTS', 'CIRRUS_RECOGNITION_DSN_FILE',
    },
    'cirrus-notifications': {  # services/notifications/notifications/__main__.py --from-environment
        'CIRRUS_NOTIFICATIONS_DSN_FILE', 'KAFKA_BOOTSTRAP_SERVERS',
        'CIRRUS_KAFKA_CA_FILE',  # required there, read by services/kafka_tls.py (S03-17)
    },
    'cirrus-recognition-api': KEYSTONE_SETTINGS | {  # services/recognition/__main__.py
        'CIRRUS_ATTENDANCE_BASE_URL', 'CIRRUS_ATTENDANCE_CA_FILE',
        # The service's own Keystone credential (services/auth/service_token.py).
        'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE', 'CIRRUS_RECOGNITION_AUTH_FACTORY',
        'CIRRUS_RECOGNITION_BIND_HOST', 'CIRRUS_RECOGNITION_DSN_FILE', 'CIRRUS_RECOGNITION_PORT',
        'CIRRUS_RECOGNITION_PROJECT_ID',
    },
}
# The entry point a workload must run, where the image's default would not start the service.
SERVICE_COMMANDS = {
    'cirrus-auth': ['python3', '-B', '-m', 'services.auth'],  # never --synthetic
    'cirrus-students': ['python3', '-B', '-m', 'services.students'],
    'cirrus-attendance': ['python3', '-B', '-m', 'services.attendance', '--factory',
                          'services.attendance.runtime_factory:attendance_config', '--mode', 'http',
                          '--bind', '0.0.0.0', '--port', '8080'],
    'cirrus-attendance-finalizer': ['python3', '-B', '-m', 'services.attendance', '--factory',
                                    'services.attendance.runtime_factory:finalizer_config', '--mode', 'outbox'],
    'cirrus-notifications': ['python3', '-B', '-m', 'services.notifications.notifications', '--from-environment'],
}
# Values a setting must have where the chart sets it.
SETTING_VALUES = {('cirrus-recognition', 'CIRRUS_RECOGNITION_PERSIST_RESULTS'): '1'}
# Settings a workload must not get: the process refuses them in this deployment.
FORBIDDEN_SETTINGS = {
    # Test-only fixed bearer. With CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE the API refuses to
    # start (services/recognition/__main__.py attendance_bearer).
    ('cirrus-recognition-api', 'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE'):
        'test-only; the API takes exactly one of it and CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
    # CIRRUS_AUTH_MODE=fake selects the synthetic demo; without --synthetic, Auth refuses it.
    ('cirrus-auth', 'CIRRUS_AUTH_MODE'): 'it selects the synthetic demo, which the real Auth refuses',
    # auth_validator gives services no rights and never reads the map: do not hand it over.
    ('cirrus-auth', SERVICE_MAP_SETTING): 'Auth gives services no rights and does not read the service map',
    # Least privilege (#202): the HTTP API never holds the finalizer's login.
    ('cirrus-attendance', 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE'):
        'the finalizer login belongs to cirrus-attendance-finalizer only',
}
# The finalizer refuses the HTTP process's credential settings itself (#202 P2-3,
# runtime_factory.py finalizer_config): the attendance_api DSN, the Swift credential and every
# CIRRUS_KEYSTONE_*_CREDENTIAL_FILE. EXACT_SETTINGS already keeps them out; this names why.
FORBIDDEN_SETTINGS.update({
    ('cirrus-attendance-finalizer', name): 'the Attendance finalizer refuses the HTTP credential settings'
    for name in ('CIRRUS_DATABASE_DSN_FILE', 'CIRRUS_SWIFT_CREDENTIAL_FILE',
                 'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE')})
# Workloads that get their SERVICE_SETTINGS and nothing else: no other setting, no envFrom and
# no volume beyond /tmp and the copies and ConfigMaps of those settings (least privilege, #202).
EXACT_SETTINGS = {'cirrus-attendance-finalizer'}
# Workloads that run one replica and serve nothing: no port, no Service.
SINGLE_WORKERS = {'cirrus-attendance-finalizer'}
# Workloads whose --port argument must be their http containerPort (the Service targets it).
PORT_ARGUMENTS = {'cirrus-attendance'}
# Files the code opens as private: regular, owned by the service user, mode 0400/0600, one
# link, no symlink (services/auth/keystone.py _credential and _private_object,
# services/recognition/__main__.py private_text, services/attendance/__main__.py,
# infrastructure/swift/http_adapter.py, services/notifications/notifications/__main__.py).
# A ConfigMap or Secret volume serves each key through a symlink, so wherever a workload sets
# one it must be a credentialFiles copy.
PRIVATE_FILES = {
    'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE', 'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE',
    'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE', 'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
    'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE', 'CIRRUS_DATABASE_DSN_FILE',
    'CIRRUS_RECOGNITION_DSN_FILE', 'CIRRUS_SWIFT_CREDENTIAL_FILE', 'CIRRUS_NOTIFICATIONS_DSN_FILE',
    'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE', 'CIRRUS_STUDENTS_DSN_FILE',  # services/startup.py private_line
}
# The worker loads the pinned models from this folder (services/recognition/runtime.py).
MODEL_WORKLOAD = 'cirrus-recognition'
MODEL_SETTING = 'CIRRUS_RECOGNITION_MODEL_CACHE'
# The Keystone CA: one ConfigMap for the services and the gateway's keystone-transport, and
# Traefik reads only the key tls.ca or ca.crt of it (infrastructure/kubernetes/gateway/README.md).
KEYSTONE_CA, KEYSTONE_CA_KEY, KEYSTONE_CA_SETTING = 'cirrus-keystone-ca', 'ca.crt', 'CIRRUS_KEYSTONE_CA_FILE'

ATTENDANCE_PATH = '/api/v1/attendance'


def attendance_base_url_problem(value):
    """Why AttendanceBindings (services/recognition/bindings.py) would refuse this URL, or None."""
    try:
        parts = urllib.parse.urlsplit(value or '')
        hostname = parts.hostname
    except ValueError:
        return 'is not a URL'
    if parts.scheme != 'https' or not hostname:
        return 'must be an https:// URL with a host'
    if parts.username or parts.password or parts.query or parts.fragment:
        return 'must carry no credentials, query or fragment'
    if parts.path.rstrip('/') != ATTENDANCE_PATH:
        return f'must end in {ATTENDANCE_PATH}'
    return None


def bind_host_problem(value):
    """Why services/startup.py bind_address would refuse this host, or None."""
    if not re.fullmatch(r'[A-Za-z0-9.-]+', value or ''):
        return 'must be a host name or an IPv4 address, never IPv6'
    return None


def bind_port_problem(value):
    """Why services/startup.py bind_address would refuse this port, or None."""
    if not re.fullmatch(r'[1-9][0-9]{0,4}', value or '') or int(value) > 65535:
        return 'must be a port from 1 to 65535'
    return None


def gateway_url_problem(path):
    """A rule: why this is not https://<literal IP><path>, the gateway by its floating IP. The
    gateway certificate is IP-only (S03-17), and services/attendance/runtime_factory.py _origin
    requires https and exactly this path."""
    def problem(value):
        try:
            parts = urllib.parse.urlsplit(value or '')
            host, port = parts.hostname, parts.port
        except ValueError:
            return 'is not a URL with a literal IP; the gateway is https://<gateway.floatingIp>' + path
        if parts.scheme != 'https':
            return 'must be an https:// URL'
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            return 'must carry no credentials, query or fragment'
        try:
            if '%' in (host or ''):  # a zone ID names a link, not the floating IP
                raise ValueError
            ipaddress.ip_address(host or '')
        except ValueError:
            return 'must name the gateway by its literal floating IP (gateway.floatingIp); the gateway CA is IP-only'
        if port is not None:
            return 'must use the gateway\'s port 443, without a port in the URL'
        if parts.path != path:
            return f'must be the gateway path {path}'
        return None
    return problem


GATEWAY_URLS = {('cirrus-attendance', 'CIRRUS_STUDENTS_BASE_URL'): '/api/v1/students',
                ('cirrus-attendance', 'CIRRUS_RECOGNITION_BASE_URL'): '/api/v1/recognition',
                ('cirrus-recognition-api', 'CIRRUS_ATTENDANCE_BASE_URL'): ATTENDANCE_PATH}
# The gateway CA (S03-17): scripts/tls/gateway-cert.sh writes it as ca.pem; the deployer puts it
# in this ConfigMap. Each setting that verifies the gateway reads that key and nothing else.
GATEWAY_CA = ('ConfigMap', 'cirrus-gateway-ca', 'ca.pem')
GATEWAY_CA_SETTINGS = {'cirrus-attendance': 'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE',
                       'cirrus-recognition-api': 'CIRRUS_ATTENDANCE_CA_FILE'}

# Settings whose shape the entry point checks at startup: (workload, setting) -> problem or None.
def both(*rules):
    """A rule: the first problem any of these rules finds, or None."""
    return lambda value: next((p for p in (rule(value) for rule in rules) if p), None)


# The read API's Attendance URL meets both what AttendanceBindings accepts and the gateway rule.
SETTING_RULES = {
    **{key: gateway_url_problem(path) for key, path in GATEWAY_URLS.items()},
    ('cirrus-recognition-api', 'CIRRUS_ATTENDANCE_BASE_URL'):
        both(attendance_base_url_problem, gateway_url_problem(ATTENDANCE_PATH)),
    ('cirrus-auth', 'CIRRUS_AUTH_BIND_HOST'): bind_host_problem,
    ('cirrus-auth', 'CIRRUS_AUTH_PORT'): bind_port_problem,
    ('cirrus-students', 'CIRRUS_STUDENTS_BIND_HOST'): bind_host_problem,
    ('cirrus-students', 'CIRRUS_STUDENTS_PORT'): bind_port_problem,
}
# Readiness on GET /healthz, with a timeout above this many seconds: the Students and Attendance
# probes run SELECT 1 with connect_timeout=5 (services/students/store.py,
# services/attendance/runtime_store.py), and the Auth and Students servers give a slow client
# 5 s or more (services/auth/http.py, services/students/http.py). Readiness only: a Keystone or
# database outage must not restart the process (the services' READMEs).
HEALTH_PROBES = {'cirrus-auth': 5, 'cirrus-students': 5, 'cirrus-attendance': 5}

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

def libpq_variables():
    """The libpq variables Students and the Attendance factories refuse, from the module the code uses."""
    text = (ROOT / 'services/libpq_env.py').read_text(encoding='utf-8')
    block = re.search(r'LIBPQ_VARIABLES = frozenset\(\{(.*?)\}\)', text, re.S).group(1)
    return sorted(re.findall(r"'(PG[A-Z_]+)'", block))


# Students takes its DSN from its file only and refuses every libpq variable, even empty
# (services/students/__main__.py refuse_pg_environment, services/libpq_env.py).
FORBIDDEN_SETTINGS.update({('cirrus-students', name): 'Students refuses libpq variables; the DSN comes only '
                           'from CIRRUS_STUDENTS_DSN_FILE' for name in libpq_variables()})
# Both Attendance processes take their DSN from its file only and refuse every libpq variable,
# even empty (services/attendance/runtime_factory.py _database, services/libpq_env.py).
FORBIDDEN_SETTINGS.update({(workload, name): 'Attendance refuses libpq variables; the DSN comes only from '
                           'its file' for workload in ('cirrus-attendance', 'cirrus-attendance-finalizer')
                           for name in libpq_variables()})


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
            elif release:
                # A release runs CIRRUS images only from ghcr.io/nine11-tech (release_registry.py).
                problems += [f'{where}: {p}' for p in release_registry.problems(ref)]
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
        command = SERVICE_COMMANDS.get(name)
        if command is not None:
            given = [(c.get('command') or []) + (c.get('args') or []) for c in spec.get('containers') or []]
            if given[:1] != [command]:
                problems.append(f'{name}: must run {" ".join(command)}, not {given[:1]}')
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
        for (workload, setting), rule in SETTING_RULES.items():
            if workload == name and setting in values and (why := rule(values[setting])):
                problems.append(f'{name}: {setting}={values[setting]!r} {why}')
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


def check_health_probes(docs):
    """HEALTH_PROBES workloads: readiness on GET /healthz (port http) with a long enough
    timeout, and no liveness probe."""
    problems = []
    for _, name, spec in workloads(docs):
        floor = HEALTH_PROBES.get(name)
        if floor is None:
            continue
        for container in spec.get('containers') or []:
            where = f'{name}/{container.get("name")}'
            probe = container.get('readinessProbe') or {}
            get = probe.get('httpGet') or {}
            if get.get('path') != '/healthz' or get.get('port') != 'http':
                problems.append(f'{where}: needs a readinessProbe on GET /healthz, port http')
            elif int(probe.get('timeoutSeconds') or 1) <= floor:
                problems.append(f'{where}: readinessProbe timeoutSeconds must exceed {floor} s, the '
                                'service\'s own database and socket timeout')
            for kind in ('livenessProbe', 'startupProbe'):
                if kind in container:
                    problems.append(f'{where}: no {kind}; /healthz is for readiness only, and a Keystone '
                                    'or database outage must not restart the process')
    return problems


def check_gateway(docs):
    """#61 option A: one floating IP for every gateway URL, within a workload and across the
    release, and each setting that verifies the gateway reads the gateway CA (GATEWAY_CA), not
    the Keystone or another CA."""
    problems, release_hosts = [], {}
    for _, name, spec in workloads(docs):
        for container in spec.get('containers') or []:
            where = f'{name}/{container.get("name")}'
            values = {e.get('name'): e.get('value') for e in container.get('env') or []}
            hosts = set()
            for (workload, setting), _ in GATEWAY_URLS.items():
                if workload == name and setting in values:
                    try:
                        hosts.add(urllib.parse.urlsplit(values[setting] or '').hostname)
                    except ValueError:
                        hosts.add(None)
            if len(hosts) > 1:
                problems.append(f'{where}: the gateway URLs name {len(hosts)} hosts; all must be the one '
                                'gateway.floatingIp')
            for host in hosts:
                release_hosts.setdefault(host, set()).add(name)
            setting = GATEWAY_CA_SETTINGS.get(name)
            if setting in values and mounted_from(spec, container, values[setting] or '') != GATEWAY_CA:
                problems.append(f'{where}: {setting} must be key {GATEWAY_CA[2]} of ConfigMap {GATEWAY_CA[1]}, '
                                'the gateway CA (configFiles)')
    if len(release_hosts) > 1:
        named = '; '.join(f'{host}: {", ".join(sorted(names))}' for host, names in
                          sorted(release_hosts.items(), key=lambda item: str(item[0])))
        problems.append(f'release: the gateway URLs name {len(release_hosts)} hosts ({named}); all must be '
                        'the one gateway.floatingIp')
    return problems


def volume_name(prefix, setting):
    """The chart's volume name for a credentialFiles (src) or configFiles (cfg) setting."""
    return f'{prefix}-{setting.lower().replace("_", "-")}'


POSTGRES_TLS_FIXTURE = f'{FIXTURES}/values-postgres-tls.yaml'
POSTGRES_TLS_CA_DIR = '/etc/cirrus/postgres-ca'
POSTGRES_HBA_DIR = '/etc/cirrus/postgres-hba'


def postgres_hba(docs):
    """Only the single-instance TLS chart renders this ConfigMap."""
    return next((doc for doc in docs if doc.get('kind') == 'ConfigMap'
                 and doc['metadata']['name'] == 'cirrus-postgres-hba'), None)


def postgres_ca(spec):
    """Return the ConfigMap name only for a single read-only ca.crt projection."""
    volumes = [v for v in spec.get('volumes') or [] if v.get('name') == 'postgres-ca']
    mounts = [(c, m) for c in containers(spec) for m in c.get('volumeMounts') or []
              if m.get('name') == 'postgres-ca' or m.get('mountPath') == POSTGRES_TLS_CA_DIR]
    main = (spec.get('containers') or [None])[0]
    expected = {'name': 'postgres-ca', 'mountPath': POSTGRES_TLS_CA_DIR, 'readOnly': True}
    if len(volumes) != 1 or mounts != [(main, expected)]:
        return None
    ca = (volumes[0].get('configMap') or {}).get('name')
    source = {'name': ca, 'items': [{'key': 'ca.crt', 'path': 'ca.crt'}]}
    return ca if volumes[0] == {'name': 'postgres-ca', 'configMap': source} else None


def check_postgres_tls(docs):
    """Check what the chart controls. Each service's DSN is an external Secret."""
    hba = postgres_hba(docs)
    if hba is None:
        if any(f'hba_file={POSTGRES_HBA_DIR}/pg_hba.conf' in (c.get('args') or [])
               for _, name, spec in workloads(docs) if name == 'cirrus-postgres'
               for c in spec.get('containers') or []):
            return ['cirrus-postgres: missing TLS HBA ConfigMap']
        return []
    problems = []
    rules = [line.split() for line in (hba.get('data') or {}).get('pg_hba.conf', '').splitlines() if line.strip()]
    if rules != [['local', 'all', 'all', 'scram-sha-256'],
                 ['hostssl', 'all', 'all', '0.0.0.0/0', 'scram-sha-256'],
                 ['hostssl', 'all', 'all', '::/0', 'scram-sha-256']]:
        problems.append('cirrus-postgres: only local SCRAM and hostssl SCRAM on IPv4/IPv6 are allowed')
    pods = {name: spec for _, name, spec in workloads(docs)}
    pod = pods.get('cirrus-postgres', {})
    server = (pod.get('containers') or [{}])[0]
    args = server.get('args') or []
    settings = {'ssl=on', 'ssl_min_protocol_version=TLSv1.2', f'hba_file={POSTGRES_HBA_DIR}/pg_hba.conf',
                f'ssl_key_file={CREDENTIAL_FILE_DIR}/postgres_tls_key',
                f'ssl_cert_file={CREDENTIAL_FILE_DIR}/postgres_tls_cert'}
    if args[:1] != ['postgres'] or args[1::2] != ['-c'] * len(settings) or set(args[2::2]) != settings:
        problems.append('cirrus-postgres: expected TLS 1.2 minimum, server key, certificate and HBA settings')
    volumes = {v['name']: v for v in pod.get('volumes') or []}
    mounts = {m['mountPath']: m for m in server.get('volumeMounts') or []}
    for path, source, field, expected in ((CREDENTIAL_FILE_DIR, 'emptyDir', 'medium', 'Memory'),
                                          (POSTGRES_HBA_DIR, 'configMap', 'name', 'cirrus-postgres-hba')):
        mount = mounts.get(path, {})
        volume = volumes.get(mount.get('name'), {})
        if mount.get('readOnly') is not True or (volume.get(source) or {}).get(field) != expected:
            problems.append(f'cirrus-postgres: {path} must be read-only from {expected}')
    installer = (pod.get('initContainers') or [{}])[0]
    sources = [mounted_from(pod, installer, f'/run/cirrus/secret-sources/postgres_tls_{part}/value')
               for part in ('cert', 'key')]
    if not sources[0] or not sources[0][1] or sources != [('Secret', sources[0][1], key) for key in ('tls.crt', 'tls.key')]:
        problems.append('cirrus-postgres: the installer needs tls.crt and tls.key from the same Secret')
    jobs = {ROLES_JOB, 'cirrus-migrations'}
    ca = postgres_ca(pods.get(ROLES_JOB, {}))
    for name in sorted(jobs | {service for service, _ in ROLE_LOGINS.values()}):
        spec = pods.get(name, {})
        if not ca or postgres_ca(spec) != ca:
            problems.append(f'{name}: must mount only ca.crt from the shared PostgreSQL CA ConfigMap read-only')
        if name in jobs:
            env = {e['name']: e.get('value') for e in (spec.get('containers') or [{}])[0].get('env') or []}
            for key, value in (('PGHOST', 'cirrus-postgres'), ('PGSSLMODE', 'verify-full'),
                               ('PGSSLROOTCERT', f'{POSTGRES_TLS_CA_DIR}/ca.crt'), ('PGGSSENCMODE', 'disable')):
                if env.get(key) != value:
                    problems.append(f'{name}: {key} must be {value}')
    return problems


def check_split(docs):
    """Least privilege between the Attendance processes (#202): an EXACT_SETTINGS workload gets
    its settings and mounts only; a SINGLE_WORKERS workload runs one replica and serves nothing;
    a PORT_ARGUMENTS workload listens on its http containerPort."""
    problems = []
    services = {doc['metadata']['name'] for doc in docs if doc.get('kind') == 'Service'}
    for doc, name, spec in workloads(docs):
        if name in EXACT_SETTINGS:
            allowed = SERVICE_SETTINGS[name]
            volumes = {'tmp', 'secret-files'} | {volume_name(p, s) for s in allowed for p in ('src', 'cfg')}
            if statefulset(docs, 'cirrus-postgres-standby'):
                # S03-23 HA only: the PostgreSQL CA its DSN's sslrootcert names (check_postgres_clients).
                volumes.add('postgres-ca')
            for container in containers(spec):
                where = f'{name}/{container.get("name")}'
                extra = sorted({e.get('name') for e in container.get('env') or []} - allowed)
                if extra:
                    problems.append(f'{where}: takes only {", ".join(sorted(allowed))}, not {", ".join(extra)}')
                if container.get('envFrom'):
                    problems.append(f'{where}: takes only its own settings, no envFrom')
            if name == 'cirrus-attendance-finalizer' and postgres_hba(docs) and postgres_ca(spec):
                volumes.add('postgres-ca')
            for volume in spec.get('volumes') or []:
                if volume.get('name') not in volumes:
                    problems.append(f'{name}: volume "{volume.get("name")}" is not one of its own settings\' '
                                    'files; it mounts nothing else')
        if name in SINGLE_WORKERS:
            if (doc.get('spec') or {}).get('replicas', 1) != 1:
                problems.append(f'{name}: runs exactly one replica')
            if name in services or any(c.get('ports') for c in spec.get('containers') or []):
                problems.append(f'{name}: serves nothing, so no port and no Service')
        if name in PORT_ARGUMENTS:
            for container in spec.get('containers') or []:
                arguments = (container.get('command') or []) + (container.get('args') or [])
                given = arguments[arguments.index('--port') + 1] if '--port' in arguments[:-1] else None
                ports = [str(p.get('containerPort')) for p in container.get('ports') or [] if p.get('name') == 'http']
                if not ports or given != ports[0]:
                    problems.append(f'{name}/{container.get("name")}: --port {given} must be its http '
                                    f'containerPort {ports[0] if ports else None} (the Service targets it)')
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


def check_keystone_ca(docs):
    """Every read of the Keystone CA ConfigMap uses key ca.crt, the key the gateway also reads,
    and CIRRUS_KEYSTONE_CA_FILE comes from that key."""
    problems = []
    for _, name, spec in workloads(docs):
        for volume in spec.get('volumes') or []:
            sources = [volume.get('configMap') or {}] + [s.get('configMap') or {}
                                                         for s in (volume.get('projected') or {}).get('sources') or []]
            for source in sources:
                if source.get('name') != KEYSTONE_CA:
                    continue
                keys = [item.get('key') for item in source.get('items') or []]
                if not keys or set(keys) != {KEYSTONE_CA_KEY}:
                    problems.append(f'{name}: volume "{volume.get("name")}" reads ConfigMap {KEYSTONE_CA} with keys '
                                    f'{keys or "all"}; only {KEYSTONE_CA_KEY}, the key the gateway reads too')
        for container in containers(spec):
            path = next((e.get('value') for e in container.get('env') or [] if e.get('name') == KEYSTONE_CA_SETTING), None)
            if path is not None and mounted_from(spec, container, path) != ('ConfigMap', KEYSTONE_CA, KEYSTONE_CA_KEY):
                problems.append(f'{name}/{container.get("name")}: {KEYSTONE_CA_SETTING} must be key {KEYSTONE_CA_KEY} '
                                f'of ConfigMap {KEYSTONE_CA} (configFiles)')
    return problems


def check_teacher_web(docs):
    """teacher-web serves the static REST build: it must hold nothing the browser should not
    see, and it must match its image (scripts/checks/web_image.py) and the gateway route."""
    found = [(doc, spec) for doc, name, spec in workloads(docs) if name == TEACHER_WEB]
    if not found:
        return []  # check_placement reports a plan component that is neither rendered nor reserved
    (doc, spec), problems = found[0], []
    if doc.get('kind') != 'Deployment':
        problems.append(f'{TEACHER_WEB}: must be a Deployment')
    if spec.get('initContainers') or len(spec.get('containers') or []) != 1:
        problems.append(f'{TEACHER_WEB}: exactly one container and no init container (no credential file)')
    for volume in spec.get('volumes') or []:
        if set(volume) - {'name', 'emptyDir'}:
            problems.append(f'{TEACHER_WEB}: volume "{volume.get("name")}" must be an emptyDir '
                            '(no Secret, ConfigMap or other source)')
    pod = spec.get('securityContext') or {}
    user = f'{pod.get("runAsUser")}:{pod.get("runAsGroup")}'
    if user != web_image.USER:
        problems.append(f'{TEACHER_WEB}: runs as {user}, but the image is built for {web_image.USER}')
    for container in spec.get('containers') or []:
        where = f'{TEACHER_WEB}/{container.get("name")}'
        names = [env.get('name') for env in container.get('env') or []]
        if names or container.get('envFrom'):
            problems.append(f'{where}: holds no setting or credential (env {", ".join(map(str, names)) or "envFrom"}); '
                            'its settings are build arguments, visible to every browser')
        ports = [(p.get('name'), p.get('containerPort')) for p in container.get('ports') or []]
        if ports != [('http', web_image.PORT)]:
            problems.append(f'{where}: ports {ports}, expected [("http", {web_image.PORT})] (the image listens there)')
        get = ((container.get('readinessProbe') or {}).get('httpGet')) or {}
        if (get.get('path'), get.get('port')) != (web_image.HEALTH_PATH, 'http'):
            problems.append(f'{where}: needs a readinessProbe on GET {web_image.HEALTH_PATH} port http '
                            '(the gateway sends traffic only to ready pods)')
    services = [d for d in docs if d.get('kind') == 'Service' and d['metadata']['name'] == TEACHER_WEB]
    if not services or [p.get('name') for p in services[0]['spec'].get('ports') or []] != ['http']:
        problems.append(f'{TEACHER_WEB}: needs a Service with one port named http (gateway route)')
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
    if kafka_ha_brokers(docs):
        # S03-23: the HA chart's topics take the HA replication factor and min.insync.replicas.
        replication, min_isr = ha_settings(root)
        config = {**config, 'min.insync.replicas': str(min_isr)}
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


def secret_sources(spec):
    """{source mount folder name: Secret name} for a pod's credential-file volumes."""
    volumes = {v['name']: (v.get('secret') or {}).get('secretName') for v in spec.get('volumes') or []
               if v.get('secret')}
    found = {}
    for container in spec.get('initContainers') or []:
        for mount in container.get('volumeMounts') or []:
            if mount.get('name') in volumes and mount.get('mountPath', '').startswith('/run/cirrus/secret-sources/'):
                found[mount['mountPath'].rsplit('/', 1)[1]] = volumes[mount['name']]
    return found


def check_roles(root, docs):
    jobs = {name: spec for doc, name, spec in workloads(docs) if doc.get('kind') == 'Job'}
    if ROLES_JOB not in jobs:
        # S03-23 HA fencing step: no writer to run against, so check_ha_postgres requires it absent.
        return [] if postgres_writer_fenced(docs) else [f'{ROLES_JOB}: the database roles Job must be rendered']
    problems = []
    catalogue = sorted(p.stem for p in (Path(root) / ROLES_DIR).glob('*.sql'))
    spec = jobs[ROLES_JOB]
    command = [a for c in spec.get('containers') or [] for a in (c.get('command') or [])]
    logins = dict(command[i + 1].split('=', 1) for i, a in enumerate(command[:-1]) if a == '--login')
    if sorted(logins) != catalogue:
        problems.append(f'{ROLES_JOB}: logins {sorted(logins)} differ from {ROLES_DIR} {catalogue}')
    known = sorted({**ROLE_LOGINS, **JOB_ONLY_LOGINS})
    if known != catalogue or set(ROLE_LOGINS) & set(JOB_ONLY_LOGINS):
        problems.append(f'k8s_render ROLE_LOGINS and JOB_ONLY_LOGINS {known} differ from {ROLES_DIR} {catalogue}')
    job_sources = secret_sources(spec)
    for role, secret in sorted(JOB_ONLY_LOGINS.items()):
        if role in logins and job_sources.get(role) != secret:
            problems.append(f'{ROLES_JOB}: {role} reads Secret {job_sources.get(role)!r}, expected {secret!r}')
    services = {name: s for _, name, s in workloads(docs)}
    for role, (service, setting) in sorted(ROLE_LOGINS.items()):
        if role not in logins:
            continue
        if service not in services:
            problems.append(f'{ROLES_JOB}: {role} is the login of {service}, which is not rendered')
            continue
        # The DSN holds the role's password: the service must read the init container's copy,
        # not a ConfigMap file, a secretKeyRef value or a plain env value under the same name.
        path = f'{CREDENTIAL_FILE_DIR}/{setting.lower()}'
        given = [env for c in services[service].get('containers') or [] for env in c.get('env') or []
                 if env.get('name') == setting]
        if not given or any(env.get('value') != path or 'valueFrom' in env for env in given):
            problems.append(f'{service}: {setting} must be the credential-file copy {path} '
                            f'(credentialFiles), never a ConfigMap, secretEnv or env value')
        wanted = secret_sources(services[service]).get(setting.lower())
        got = job_sources.get(role)
        if not wanted or got != wanted:
            problems.append(f'{ROLES_JOB}: {role} reads Secret {got!r}, but {service} reads its '
                            f'{setting} from {wanted!r}')
    # A login's DSN Secret reaches only its own workload, under any setting name: the HTTP API
    # must never hold the finalizer login, nor any service another one's (least privilege).
    owners = {job_sources[role]: service for role, (service, _) in ROLE_LOGINS.items() if role in job_sources}
    for _, name, pod in workloads(docs):
        if name == ROLES_JOB:
            continue
        for volume in pod.get('volumes') or []:
            login = (volume.get('secret') or {}).get('secretName')
            if login in owners and owners[login] != name:
                problems.append(f'{name}: mounts Secret {login}, the database login of {owners[login]}; '
                                'only that workload may')
    weights = {doc['metadata']['name']: int((doc['metadata'].get('annotations') or {}).get('helm.sh/hook-weight', 0))
               for doc in docs if doc.get('kind') == 'Job'}
    if 'cirrus-migrations' not in weights or weights[ROLES_JOB] <= weights['cirrus-migrations']:
        problems.append(f'{ROLES_JOB}: must run after cirrus-migrations (a higher hook weight)')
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
        # S03-23: a broker pod's own name (<pod>.<service>.<ns>...) counts too, for a pod the
        # StatefulSet that the Service governs runs.
        pods = {f'{d["metadata"]["name"]}-{i}.{(d.get("spec") or {}).get("serviceName")}'
                for d in docs if d.get('kind') == 'StatefulSet' for i in range(replicas(d))}
        for address in (value or '').split(',') or ['']:
            match = re.fullmatch(r'((?:[a-z0-9-]+\.)?([a-z0-9-]+))\.' + NAMESPACE + r'\.svc\.cluster\.local:([0-9]+)',
                                 address)
            if not match or ('.' in match[1] and match[1] not in pods) or int(match[3]) not in services.get(match[2], set()):
                problems.append(f'{where}: env {variable}={value} must be <service>.{NAMESPACE}.svc.cluster.local:<port> '
                                'of a rendered Service; KEDA resolves it from its own namespace')
                break
    return problems


def mounted_from(spec, container, path):
    """(kind, name, item keys) of the volume mounted at the folder holding `path`, else None."""
    folder = path.rsplit('/', 1)[0] if path else ''
    mounts = {m.get('mountPath'): m.get('name') for m in container.get('volumeMounts') or []}
    volume = next((v for v in spec.get('volumes') or [] if v.get('name') == mounts.get(folder)), None)
    if not volume:
        return None
    for kind, field in (('Secret', 'secret'), ('ConfigMap', 'configMap')):
        if volume.get(field):
            source = volume[field]
            items = {i.get('path'): i.get('key') for i in source.get('items') or []}
            return kind, source.get('secretName') or source.get('name'), items.get(path.rsplit('/', 1)[1])
    return 'other', None, None


def listeners(value):
    """[(name, host, port)] from a Kafka listener list such as TLS://:9092,CONTROLLER://localhost:9093."""
    found = []
    for item in (value or '').split(','):
        match = re.fullmatch(r'([A-Z_]+)://(\[[^]]*\]|[^:]*):([0-9]+)', item.strip())
        found.append((match[1], match[2], match[3]) if match else (item, None, None))
    return found


def check_kafka_tls(root, docs):
    """S03-17: the broker takes TLS only on the network, and every client verifies it against the
    one CA ConfigMap (the services, the topic Job and the KEDA TriggerAuthentication)."""
    brokers = [(pod, c) for doc, name, pod in workloads(docs) if name == KAFKA and doc.get('kind') == 'StatefulSet'
               for c in (pod.get('containers') or [])[:1]]
    if not brokers:
        return []
    pod, broker = brokers[0]
    env = {e.get('name'): e.get('value') for e in broker.get('env') or []}
    problems = []
    protocols = dict(item.split(':', 1) for item in (env.get('KAFKA_LISTENER_SECURITY_PROTOCOL_MAP') or '').split(',')
                     if ':' in item)
    for name, host, port in listeners(env.get('KAFKA_LISTENERS')):
        if host is None:
            problems.append(f'{KAFKA}: listener {name!r} is not NAME://host:port')
        elif protocols.get(name) != 'SSL' and host not in LOOPBACK:
            problems.append(f'{KAFKA}: listener {name} is {protocols.get(name)} on {host or "every address"}:{port}; '
                            'only TLS may be reachable from the network (S03-17)')
    for name, _, _ in listeners(env.get('KAFKA_ADVERTISED_LISTENERS')):
        if protocols.get(name) != 'SSL':
            problems.append(f'{KAFKA}: advertised listener {name} is {protocols.get(name)}, not SSL')
    if protocols.get(env.get('KAFKA_INTER_BROKER_LISTENER_NAME')) != 'SSL':
        problems.append(f'{KAFKA}: the inter-broker listener must be SSL')
    versions = set((env.get('KAFKA_SSL_ENABLED_PROTOCOLS') or '').split(','))
    if not versions or not versions <= TLS_VERSIONS:
        problems.append(f'{KAFKA}: KAFKA_SSL_ENABLED_PROTOCOLS must be a subset of {sorted(TLS_VERSIONS)}')
    for setting, wanted in (('KAFKA_SSL_KEYSTORE_TYPE', 'PEM'), ('KAFKA_SSL_TRUSTSTORE_TYPE', 'PEM'),
                            ('KAFKA_SSL_ENDPOINT_IDENTIFICATION_ALGORITHM', 'https')):
        if env.get(setting) != wanted:
            problems.append(f'{KAFKA}: {setting} must be {wanted!r}')
    # The private key reaches the broker as the services' credential files do: copied from a
    # Secret by the init container (check_credential_files checks that folder and its mount).
    if not credential_file_path(env.get('KAFKA_SSL_KEYSTORE_LOCATION')):
        problems.append(f'{KAFKA}: KAFKA_SSL_KEYSTORE_LOCATION must be in {CREDENTIAL_FILE_DIR}, copied '
                        'from a Secret by the init container')
    ca = mounted_from(pod, broker, env.get('KAFKA_SSL_TRUSTSTORE_LOCATION') or '')
    if not ca or ca[0] != 'ConfigMap' or not ca[2]:
        problems.append(f'{KAFKA}: KAFKA_SSL_TRUSTSTORE_LOCATION must be a key of a mounted ConfigMap (the CA)')
        return problems
    for doc, name, spec in workloads(docs):
        if name == KAFKA:
            continue
        for container in spec.get('containers') or []:
            values = {e.get('name'): e.get('value') for e in container.get('env') or []}
            where = f'{name}/{container.get("name")}'
            if name == TOPICS_JOB:
                script = ' '.join(container.get('args') or [])
                runs = len(re.findall(r'"\$(?:bin|cfg)" ', script))
                secured = script.count('--command-config /tmp/client.properties')
                location = re.search(r'ssl\.truststore\.location=(\S+)', script)
                if not runs or runs != secured or 'security.protocol=SSL' not in script:
                    problems.append(f'{where}: every kafka-topics.sh run must use --command-config with '
                                    'security.protocol=SSL')
                if 'ssl.endpoint.identification.algorithm=https' not in script:
                    problems.append(f'{where}: the topic client must check the broker host name (https)')
                if not location or mounted_from(spec, container, location[1]) != ca:
                    problems.append(f'{where}: ssl.truststore.location must be {ca[2]} of ConfigMap {ca[1]}')
                continue
            if not any(values.get(s) for s in KAFKA_BOOTSTRAP_SETTINGS):
                continue
            if KAFKA_CA_SETTING not in values:
                problems.append(f'{where}: Kafka client without {KAFKA_CA_SETTING}; the broker accepts TLS only')
            elif mounted_from(spec, container, values[KAFKA_CA_SETTING] or '') != ca:
                problems.append(f'{where}: {KAFKA_CA_SETTING} must be key {ca[2]} of ConfigMap {ca[1]}, '
                                'the broker CA')
    path = Path(root) / TRIGGER_AUTH
    if path.is_file():
        refs = (json.loads(path.read_text(encoding='utf-8')).get('spec') or {}).get('configMapTargetRef') or []
        given = [(r.get('name'), r.get('key')) for r in refs if r.get('parameter') == 'ca']
        if given != [ca[1:]]:
            problems.append(f'TriggerAuthentication ({TRIGGER_AUTH}): ca {given} must be key {ca[2]} of '
                            f'ConfigMap {ca[1]}, the broker CA, or KEDA cannot read the lag')
    return problems


def within(path, folder):
    folder = folder.rstrip('/')
    return path.rstrip('/') == folder or path.startswith(folder + '/')


def check_stateful_data(docs):
    """S03-11: each StatefulSet's data folder is on its PersistentVolumeClaim, below the claim's
    root, and not shadowed by a VOLUME its image declares (DATA_DIRS). S03-23: the claim is one of
    the StatefulSet's volumeClaimTemplates, so each replica (each HA broker or member) has its own;
    a pod volume naming one existing claim would be shared by every replica."""
    problems = []
    for doc, name, spec in workloads(docs):
        if doc.get('kind') != 'StatefulSet':
            continue
        claims = {(t.get('metadata') or {}).get('name')
                  for t in (doc.get('spec') or {}).get('volumeClaimTemplates') or []}
        shared = {v.get('name'): (v.get('persistentVolumeClaim') or {}).get('claimName')
                  for v in spec.get('volumes') or [] if 'persistentVolumeClaim' in v}
        for container in spec.get('containers') or []:
            rule = DATA_DIRS.get((name, container.get('name')))
            if not rule:
                continue
            setting, default, image_volumes = rule
            where = f'{name}/{container.get("name")}'
            env = {e.get('name'): e.get('value') for e in container.get('env') or []}
            folders = [f.strip() for f in (env.get(setting) or default or '').split(',') if f.strip()]
            if not folders:
                problems.append(f'{where}: {setting} is not set; the data folder must be on the PersistentVolumeClaim')
                continue
            mounts = [(m.get('mountPath') or '', m.get('name')) for m in container.get('volumeMounts') or []]
            exact = {path.rstrip('/') for path, _ in mounts}
            for folder in folders:
                layers = [(path, f'volume {volume}', volume in claims) for path, volume in mounts
                          if path and within(folder, path)]
                layers += [(path, f'the image VOLUME {path}', False) for path in image_volumes
                           if path.rstrip('/') not in exact and within(folder, path)]
                if not layers:
                    problems.append(f'{where}: {setting} {folder} is on no volume; it must be on the '
                                    'PersistentVolumeClaim')
                    continue
                path, what, on_claim = max(layers, key=lambda layer: len(layer[0].rstrip('/')))
                volume = next((v for p, v in mounts if p == path), None)
                if not on_claim and volume in shared:
                    problems.append(f'{where}: {setting} {folder} is on the claim {shared[volume]}, which every '
                                    'replica shares; each replica needs its own (volumeClaimTemplates)')
                elif not on_claim:
                    problems.append(f'{where}: {setting} {folder} is on {what}, not on the PersistentVolumeClaim, '
                                    'so it is lost at every restart')
                elif folder.rstrip('/') == path.rstrip('/'):
                    problems.append(f'{where}: {setting} {folder} is the root of {what}; use a folder below it '
                                    '(a file system root holds lost+found)')
    return problems


# --- S03-23 (#60): the opt-in HA data tier ------------------------------------------------

POD_INDEX = "metadata.labels['apps.kubernetes.io/pod-index']"
POSTGRES_MEMBERS = ('cirrus-postgres', 'cirrus-postgres-standby')
POSTGRES_WRITER = 'cirrus-postgres'
REPLICATION_LOGIN_JOB = 'cirrus-postgres-replication-login'
POSTGRES_JOBS = ('cirrus-migrations', ROLES_JOB, REPLICATION_LOGIN_JOB)
# Where an HA PostgreSQL client finds the CA its DSN's sslrootcert names (README "HA data tier").
POSTGRES_CA_DIR = '/etc/cirrus/postgres-ca'
# StatefulSets the HA tier cannot patch in place from x1 (README "HA data tier"): replaced, on claims
# of their own. Every other StatefulSet in both renders keeps its immutable fields.
REPLACED_STATEFULSETS = {KAFKA}
STATEFULSET_IMMUTABLE = ('serviceName', 'selector', 'volumeClaimTemplates', 'podManagementPolicy')


def ha_settings(root):
    """(replicationFactor, minInsyncReplicas) of the S03-19 HA overlay (HA_DATA)."""
    kafka = json.loads((Path(root) / HA_DATA).read_text(encoding='utf-8'))['kafka']
    return int(kafka['replicationFactor']), int(kafka['minInsyncReplicas'])


def statefulset(docs, name):
    return next((d for d in docs if d.get('kind') == 'StatefulSet' and d['metadata']['name'] == name), None)


def replicas(doc):
    return (doc.get('spec') or {}).get('replicas', 1)


def template_labels(doc):
    return ((((doc.get('spec') or {}).get('template') or {}).get('metadata') or {}).get('labels') or {})


def selects(selector, labels):
    """A matchLabels selector (or a Service's plain selector) selects these labels."""
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def pdb_selector(doc):
    return ((doc.get('spec') or {}).get('selector') or {}).get('matchLabels') or {}


def kafka_ha_brokers(docs):
    """The broker StatefulSet when it runs more than one broker (the HA chart), else None."""
    doc = statefulset(docs, KAFKA)
    return doc if doc and replicas(doc) > 1 else None


def broker_addresses(doc):
    """The TLS address of every broker pod of the StatefulSet: <pod>.<service>.<ns>.svc.cluster.local:9092."""
    service = (doc.get('spec') or {}).get('serviceName')
    return {f'{KAFKA}-{i}.{service}.{NAMESPACE}.svc.cluster.local:9092' for i in range(replicas(doc))}


def eviction_budget(name, pdbs, labels, others, members, floor):
    """Problems unless exactly one PDB selects these pods, none of `others`, and keeps `floor` of
    `members` pods through voluntary evictions without blocking all of them."""
    matching = [d for d in pdbs if selects(pdb_selector(d), labels)]
    if len(matching) != 1:
        return [f'{name}: {len(matching)} PodDisruptionBudgets select its pods; exactly one must']
    pdb, problems = matching[0], []
    selector = pdb_selector(pdb)
    for other, other_labels in others:
        if selects(selector, other_labels):
            problems.append(f'PodDisruptionBudget {pdb["metadata"]["name"]}: also selects {other}')
    spec = pdb.get('spec') or {}
    if isinstance(spec.get('maxUnavailable'), int):
        kept = members - spec['maxUnavailable']
        blocked = spec['maxUnavailable'] < 1
    elif isinstance(spec.get('minAvailable'), int):
        kept = spec['minAvailable']
        blocked = spec['minAvailable'] >= members
    else:
        return problems + [f'PodDisruptionBudget {pdb["metadata"]["name"]}: needs a whole-number '
                           'maxUnavailable or minAvailable']
    if blocked:
        problems.append(f'PodDisruptionBudget {pdb["metadata"]["name"]}: prevents every voluntary eviction '
                        f'of the {members} pods')
    if kept < floor:
        problems.append(f'PodDisruptionBudget {pdb["metadata"]["name"]}: keeps {kept} of {members} pods, '
                        f'below {floor}')
    return problems


def anti_affinity(name, spec, labels):
    affinity = (spec.get('affinity') or {}).get('podAntiAffinity') or {}
    problems = []
    if affinity.get('requiredDuringSchedulingIgnoredDuringExecution'):
        problems.append(f'{name}: required pod anti-affinity leaves replicas Pending on the one general VM; '
                        'use preferred')
    preferred = [t.get('podAffinityTerm') or {} for t in affinity.get('preferredDuringSchedulingIgnoredDuringExecution') or []]
    if not any(t.get('topologyKey') == 'kubernetes.io/hostname'
               and selects((t.get('labelSelector') or {}).get('matchLabels'), labels) for t in preferred):
        problems.append(f'{name}: needs preferred pod anti-affinity on kubernetes.io/hostname for its own pods')
    return problems


def check_ha_kafka(root, docs):
    """S03-23: with more than one broker, each has its own node ID, claim and name; every listener
    is TLS (the controller too); readiness waits for the quorum; replication follows HA_DATA; one
    PDB keeps minInsyncReplicas; anti-affinity is preferred; every client and the topic Job
    bootstrap from all brokers, and the Job reconciles min.insync.replicas and checks the RF."""
    doc = kafka_ha_brokers(docs)
    if not doc:
        return []
    replication, min_isr = ha_settings(root)
    spec, pod = doc.get('spec') or {}, pod_spec(doc)
    count, labels = replicas(doc), template_labels(doc)
    problems = []
    if count < replication:
        problems.append(f'{KAFKA}: {count} brokers, fewer than the replication factor {replication}')
    if spec.get('podManagementPolicy') != 'Parallel':
        problems.append(f'{KAFKA}: podManagementPolicy must be Parallel; a broker is ready only with the quorum, '
                        'so an ordered start never gets past the first')
    broker = (pod.get('containers') or [{}])[0]
    entries = broker.get('env') or []
    env = {e.get('name'): e.get('value') for e in entries}
    source = {e.get('name'): ((e.get('valueFrom') or {}).get('fieldRef') or {}).get('fieldPath') for e in entries}
    order = [e.get('name') for e in entries]
    if source.get('KAFKA_NODE_ID') != POD_INDEX:
        problems.append(f'{KAFKA}: KAFKA_NODE_ID must come from {POD_INDEX}, one node ID per broker')
    advertised = env.get('KAFKA_ADVERTISED_LISTENERS') or ''
    service = spec.get('serviceName')
    own = f'$(POD_NAME).{service}.{NAMESPACE}.svc.cluster.local:'
    if (source.get('POD_NAME') != 'metadata.name' or own not in advertised
            or 'KAFKA_ADVERTISED_LISTENERS' not in order or order.index('POD_NAME') > order.index('KAFKA_ADVERTISED_LISTENERS')):
        problems.append(f'{KAFKA}: each broker must advertise its own pod name ({own}...), from POD_NAME '
                        '(metadata.name) set before it')
    protocols = dict(item.split(':', 1) for item in (env.get('KAFKA_LISTENER_SECURITY_PROTOCOL_MAP') or '').split(',')
                     if ':' in item)
    for listener, protocol in sorted(protocols.items()):
        if protocol != 'SSL':
            problems.append(f'{KAFKA}: listener {listener} is {protocol}; with several brokers every listener, '
                            'the controller too, must be TLS (no plaintext listener)')
    ports = {name: port for name, _, port in listeners(env.get('KAFKA_LISTENERS'))}
    for listener in ports:
        if listener not in protocols:
            problems.append(f'{KAFKA}: listener {listener} has no security protocol (plaintext by default)')
    controller = (env.get('KAFKA_CONTROLLER_LISTENER_NAMES') or '').split(',')[0]
    voters = sorted((env.get('KAFKA_CONTROLLER_QUORUM_VOTERS') or '').split(','))
    expected = sorted(f'{i}@{KAFKA}-{i}.{service}.{NAMESPACE}.svc.cluster.local:{ports.get(controller)}'
                      for i in range(count))
    if voters != expected:
        problems.append(f'{KAFKA}: KAFKA_CONTROLLER_QUORUM_VOTERS {voters} must be every broker {expected}')
    for setting, wanted in (('KAFKA_DEFAULT_REPLICATION_FACTOR', replication),
                            ('KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR', replication),
                            ('KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR', replication),
                            ('KAFKA_MIN_INSYNC_REPLICAS', min_isr), ('KAFKA_TRANSACTION_STATE_LOG_MIN_ISR', min_isr)):
        if env.get(setting) != str(wanted):
            problems.append(f'{KAFKA}: {setting} is {env.get(setting)}, must be {wanted} ({HA_DATA})')
    probe = ' '.join((((broker.get('readinessProbe') or {}).get('exec') or {}).get('command')) or [])
    if 'kafka-metadata-quorum.sh' not in probe or 'LeaderId' not in probe or '--command-config' not in probe:
        problems.append(f'{KAFKA}: readiness must be quorum-aware: kafka-metadata-quorum.sh over TLS, ready only '
                        'with an elected LeaderId')
    problems += anti_affinity(KAFKA, pod, labels)
    governing = next((d for d in docs if d.get('kind') == 'Service' and d['metadata']['name'] == service), None)
    if not governing or (governing.get('spec') or {}).get('clusterIP') != 'None' \
            or (governing.get('spec') or {}).get('publishNotReadyAddresses') is not True:
        problems.append(f'{KAFKA}: Service {service} must be headless and publishNotReadyAddresses, or the '
                        'controllers cannot find each other before the quorum exists')
    pdbs = [d for d in docs if d.get('kind') == 'PodDisruptionBudget']
    others = [(n, template_labels(d)) for d, n, _ in workloads(docs) if n != KAFKA]
    problems += eviction_budget(KAFKA, pdbs, labels, others, count, min_isr)
    addresses = broker_addresses(doc)
    for workload, name, wspec in workloads(docs):
        for item in wspec.get('containers') or []:
            values = {e.get('name'): e.get('value') for e in item.get('env') or []}
            for setting in (*KAFKA_BOOTSTRAP_SETTINGS, 'BOOTSTRAP') if name == TOPICS_JOB else KAFKA_BOOTSTRAP_SETTINGS:
                if values.get(setting) and set(values[setting].split(',')) != addresses:
                    problems.append(f'{name}/{item.get("name")}: {setting}={values[setting]} must list every broker '
                                    f'{sorted(addresses)}')
            if name == TOPICS_JOB:
                script = ' '.join(item.get('args') or [])
                if ('--alter --entity-type topics' not in script
                        or f'min.insync.replicas={min_isr}' not in script or 'ReplicationFactor' not in script):
                    problems.append(f'{name}: must reconcile existing topics: alter min.insync.replicas={min_isr} '
                                    'and require the replication factor')
                elif script.index('ReplicationFactor') > script.index('--alter --entity-type topics'):
                    problems.append(f'{name}: must require the replication factor before it alters a topic, or an '
                                    'RF 1 topic is left with min.insync.replicas above its replicas')
    return problems


def conf_settings(args):
    """{name: value} of the -c name=value server arguments."""
    found = {}
    for flag, value in zip(args, args[1:]):
        if flag == '-c' and '=' in value:
            key, _, setting = value.partition('=')
            found[key] = setting
    return found


def conninfo(value):
    return dict(item.split('=', 1) for item in (value or '').split() if '=' in item)


def config_map_text(docs, spec, container, path):
    """The text of the ConfigMap key mounted at `path`, or None."""
    source = mounted_from(spec, container, path)
    if not source or source[0] != 'ConfigMap':
        return None
    doc = next((d for d in docs if d.get('kind') == 'ConfigMap' and d['metadata']['name'] == source[1]), None)
    return ((doc or {}).get('data') or {}).get(source[2])


def postgres_writer_service_members(docs):
    """The HA members the writer Service selects."""
    service = next((d for d in docs if d.get('kind') == 'Service' and d['metadata']['name'] == POSTGRES_WRITER), None)
    selector = ((service or {}).get('spec') or {}).get('selector') or {}
    return [name for name in POSTGRES_MEMBERS
            if (doc := statefulset(docs, name)) and selects(selector, template_labels(doc))]


def postgres_writer_fenced(docs):
    """S03-23: the HA tier is rendered and its declared writer is fenced (replicas 0)."""
    if not statefulset(docs, 'cirrus-postgres-standby'):
        return False
    selected = postgres_writer_service_members(docs)
    return len(selected) == 1 and replicas(statefulset(docs, selected[0])) == 0


def init_script(spec, name):
    container = next((i for i in spec.get('initContainers') or [] if i.get('name') == name), None)
    return None if container is None else ' '.join((container.get('command') or []) + (container.get('args') or []))


def probe_text(container):
    return ' '.join((((container.get('readinessProbe') or {}).get('exec') or {}).get('command')) or [])


def check_ha_postgres(docs):
    """S03-23: two members, each its own claim; TLS only on the network; the standby verifies the
    writer as the replication login, with no password in its settings. The writer Service selects
    exactly one member, the declared writer: only it may initdb, it refuses to start on a standby's
    data and is ready only out of recovery; the other clones it, refuses a former writer's data
    and is ready only while streaming (so no second writer behind the Service, and nothing
    promotes). One PDB. The release Jobs verify the writer, and are not rendered while it is fenced;
    the replication login Job provisions the login on fresh or existing data."""
    members = {name: statefulset(docs, name) for name in POSTGRES_MEMBERS}
    if not members['cirrus-postgres-standby']:
        return []
    problems = []
    missing = [name for name, doc in members.items() if not doc]
    if missing:
        return [f'{name}: the HA PostgreSQL member is not rendered' for name in missing]
    writer_service = next((d for d in docs if d.get('kind') == 'Service' and d['metadata']['name'] == POSTGRES_WRITER),
                          None)
    selector = ((writer_service or {}).get('spec') or {}).get('selector') or {}
    selected = [name for name, doc in members.items() if selects(selector, template_labels(doc))]
    others = [n for d, n, _ in workloads(docs) if n not in POSTGRES_MEMBERS and selects(selector, template_labels(d))]
    if len(selected) != 1 or others:
        problems.append(f'Service {POSTGRES_WRITER}: must select exactly one member, the declared writer, and '
                        f'nothing else (selects {selected + others})')
    writer = selected[0] if len(selected) == 1 else None
    fenced, cas = [], set()
    for name, doc in members.items():
        spec = pod_spec(doc)
        if replicas(doc) > 1:
            problems.append(f'{name}: one pod per member; a second replica would be an unmanaged copy')
        if replicas(doc) == 0:
            fenced.append(name)
        server = next((c for c in spec.get('containers') or [] if c.get('name') == 'postgres'), {})
        guard, clone = init_script(spec, 'writer-guard'), init_script(spec, 'clone-standby')
        probe = probe_text(server)
        if name == writer:
            if clone is not None or guard is None or 'standby.signal' not in guard or 'exit 1' not in guard:
                problems.append(f'{name}: the declared writer must refuse to start on a standby\'s data '
                                '(writer-guard on standby.signal) and must not clone')
            if 'NOT pg_is_in_recovery()' not in probe or 'pg_stat_wal_receiver' in probe:
                problems.append(f'{name}: the declared writer must be ready only out of recovery, or the writer '
                                'Service routes to a standby')
        elif writer:
            if guard is not None or clone is None or 'pg_basebackup' not in clone \
                    or '! -f "$PGDATA/standby.signal"' not in clone or 'initdb' in clone:
                problems.append(f'{name}: not the writer, so it must clone the writer (pg_basebackup), refuse a '
                                'former writer\'s data (no standby.signal) and never initdb')
            if 'pg_is_in_recovery()' not in probe or 'streaming' not in probe or 'NOT pg_is_in_recovery()' in probe:
                problems.append(f'{name}: a standby must be ready only while in recovery and streaming')
        if any(m.get('mountPath') == '/docker-entrypoint-initdb.d' for m in server.get('volumeMounts') or []):
            problems.append(f'{name}: no initdb scripts; they run on an empty claim only, never on the x1 data '
                            f'({REPLICATION_LOGIN_JOB} provisions the replication login)')
        settings = conf_settings(server.get('args') or [])
        if settings.get('ssl') != 'on':
            problems.append(f'{name}: ssl must be on')
        for key in ('ssl_cert_file', 'ssl_key_file'):
            if not credential_file_path(settings.get(key)):
                problems.append(f'{name}: {key} must be in {CREDENTIAL_FILE_DIR}, copied from a Secret')
        hba = config_map_text(docs, spec, server, settings.get('hba_file') or '')
        if hba is None:
            problems.append(f'{name}: hba_file must be a key of a mounted ConfigMap')
        else:
            for line in hba.splitlines():
                fields = line.split('#', 1)[0].split()
                if fields and (fields[0] not in ('local', 'hostssl') or (fields[0] == 'hostssl' and 'trust' in fields)):
                    problems.append(f'{name}: pg_hba line {" ".join(fields)!r}: only hostssl with a password method '
                                    'may reach the network (no plaintext)')
        info = conninfo(settings.get('primary_conninfo'))
        ca = mounted_from(spec, server, info.get('sslrootcert') or '')
        if (info.get('host') != POSTGRES_WRITER or info.get('sslmode') != 'verify-full' or not ca
                or ca[0] != 'ConfigMap' or not credential_file_path(info.get('passfile')) or 'password' in info):
            problems.append(f'{name}: primary_conninfo must reach {POSTGRES_WRITER} with sslmode=verify-full, a '
                            f'mounted CA ConfigMap and a passfile in {CREDENTIAL_FILE_DIR}, and no password')
        elif ca:
            cas.add(ca)
        if info.get('user') in ROLE_LOGINS:
            problems.append(f'{name}: the replication login {info.get("user")} is a service role; the roles Job '
                            'would take its REPLICATION attribute away')
    if len(fenced) > 1:
        problems.append('PostgreSQL HA: both members are fenced (replicas 0)')
    group = [template_labels(doc) for doc in members.values()]
    pdbs = [d for d in docs if d.get('kind') == 'PodDisruptionBudget']
    matching = [d for d in pdbs if all(selects(pdb_selector(d), labels) for labels in group)]
    if not matching:
        problems.append('PostgreSQL HA: no PodDisruptionBudget selects both members')
    else:
        others = [(n, template_labels(d)) for d, n, _ in workloads(docs) if n not in POSTGRES_MEMBERS]
        problems += eviction_budget('PostgreSQL HA', pdbs, group[0], others, len(group), 1)
    jobs = {name: spec for _, name, spec in workloads(docs) if name in POSTGRES_JOBS}
    if writer in fenced and jobs:
        problems.append(f'PostgreSQL HA: the writer {writer} is fenced, so {sorted(jobs)} have no writer to run '
                        'against and would hold `helm upgrade`; they must not be rendered')
    elif writer not in fenced and REPLICATION_LOGIN_JOB not in jobs:
        problems.append(f'PostgreSQL HA: {REPLICATION_LOGIN_JOB} must provision the replication login (the x1 '
                        'data never runs initdb again)')
    for name, spec in jobs.items():
        for item in spec.get('containers') or []:
            env = {e.get('name'): e.get('value') for e in item.get('env') or []}
            ca = mounted_from(spec, item, env.get('PGSSLROOTCERT') or '')
            if env.get('PGHOST') != POSTGRES_WRITER or env.get('PGSSLMODE') != 'verify-full' or not ca \
                    or (cas and ca not in cas):
                problems.append(f'{name}/{item.get("name")}: must reach {POSTGRES_WRITER} with PGSSLMODE=verify-full '
                                'and PGSSLROOTCERT from the CA the standby uses')
            if name == REPLICATION_LOGIN_JOB:
                script = ' '.join((item.get('command') or []) + (item.get('args') or []))
                sql = config_map_text(docs, spec, item, '/etc/cirrus/postgres-ha/replication-login.sql') or ''
                user = conninfo(conf_settings(next(
                    (c for c in pod_spec(members[POSTGRES_WRITER]).get('containers') or []), {}).get('args') or [])
                    .get('primary_conninfo')).get('user')
                if ('\\password' not in script or 'PASSWORD' in script or f'role={user}' not in script
                        or 'replication-login.sql' not in script):
                    problems.append(f'{name}: must run replication-login.sql for {user} and set the password with '
                                    'psql \\password only (a SCRAM verifier, never the password in SQL)')
                for rule in ('CREATE ROLE', 'rolsuper', 'pg_auth_members', 'REPLICATION NOSUPERUSER'):
                    if rule not in sql:
                        problems.append(f'{name}: replication-login.sql must keep {rule!r} (create if missing, refuse '
                                        'a superuser or memberships, set exactly the attributes)')
    if len(cas) > 1:
        problems.append(f'PostgreSQL HA: the members verify the writer against different CAs {sorted(cas)}')
    problems += check_postgres_clients(docs, cas)
    return problems


def check_postgres_clients(docs, cas):
    """S03-23 HA: every PostgreSQL client (a ROLE_LOGINS DSN credential) mounts the CA the members use
    at POSTGRES_CA_DIR, so a DSN with sslmode=verify-full sslrootcert=POSTGRES_CA_DIR/ca.pem verifies
    the writer. The mount carries no setting: the DSN names the file."""
    problems = []
    clients = {(workload, setting) for workload, setting in ROLE_LOGINS.values()}
    for _, name, spec in workloads(docs):
        for container in spec.get('containers') or []:
            settings = {e.get('name') for e in container.get('env') or []}
            if not any((name, s) in clients for s in settings):
                continue
            ca = mounted_from(spec, container, f'{POSTGRES_CA_DIR}/ca.pem')
            if not ca or ca[0] != 'ConfigMap' or (cas and ca not in cas):
                problems.append(f'{name}/{container.get("name")}: a PostgreSQL client in HA mode must mount the '
                                f'members\' CA at {POSTGRES_CA_DIR}/ca.pem (its DSN\'s sslrootcert)')
    return problems


def claim_templates(spec):
    return {(t.get('metadata') or {}).get('name') for t in spec.get('volumeClaimTemplates') or []}


def check_ha_transition(x1_docs, ha_docs):
    """S03-23: going from the x1 release to HA (and back) with `helm upgrade`. A StatefulSet in both
    renders keeps its immutable fields (the API refuses to change them), so it is patched in place on
    its claims; one in REPLACED_STATEFULSETS is replaced (README "HA data tier"), on claims none of
    which is an x1 claim, so the x1 data stays for a rollback."""
    problems = []
    for doc in ha_docs:
        if doc.get('kind') != 'StatefulSet':
            continue
        name = doc['metadata']['name']
        old = statefulset(x1_docs, name)
        if not old:
            continue
        new_spec, old_spec = doc.get('spec') or {}, old.get('spec') or {}
        if name in REPLACED_STATEFULSETS:
            shared = claim_templates(new_spec) & claim_templates(old_spec)
            if shared:
                problems.append(f'{name}: replaced for HA, so its claim templates must differ from x1\'s; '
                                f'{sorted(shared)} would put an HA broker on the x1 claim')
            continue
        for field in STATEFULSET_IMMUTABLE:
            if new_spec.get(field) != old_spec.get(field):
                problems.append(f'{name}: {field} differs from the x1 StatefulSet; it is immutable, so `helm upgrade` '
                                'from x1 is refused (keep it, or replace the StatefulSet with a runbook step)')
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
            + check_health_probes(docs) + check_gateway(docs) + check_split(docs) + check_postgres_tls(docs)
            + check_model_cache(docs) + check_keystone_ca(docs) + check_teacher_web(docs)
            + check_topics(root, docs) + check_roles(root, docs) + check_kafka_tls(root, docs)
            + check_stateful_data(docs) + check_ha_kafka(root, docs) + check_ha_postgres(docs)
            + check_autoscaling_handoff(docs, scaled)
            + check_security(docs) + check_secrets(docs) + check_placement(docs, placement, pools, scaled))


# --- helm in a container ------------------------------------------------------------------

def helm_container(root, script, args, text):
    """(exit status, stdout, stderr) of `script` (sh, with args) in the pinned helm image: no network,
    the root mounted read-only, text on stdin."""
    image = load_manifest(root)['images']['helm']['target']
    command = ['docker', 'run', '--rm', '-i', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', '65534:65534',
               '--tmpfs', '/tmp:rw,size=64m', '-v', f'{Path(root).resolve()}:/src:ro', '-w', '/src',
               '--entrypoint', 'sh', image, '-c', script, 'helm', *args]
    try:
        result = subprocess.run(command, input=text, capture_output=True,
                                text=True, check=False, timeout=TIMEOUT)
    except FileNotFoundError:
        return 127, '', 'docker is not installed'
    except subprocess.TimeoutExpired:
        return 124, '', f'timed out after {TIMEOUT} s'
    return result.returncode, result.stdout, result.stderr


def helm(root, values=VALUES, override=None):
    """(exit status, stdout, stderr) of lint + template + convert in the pinned helm image."""
    # override: a dict (sent as JSON) or a values file's own YAML text, piped in as is.
    text = override if isinstance(override, str) else json.dumps(override or {})
    return helm_container(root, HELM_SCRIPT, (CHART, values, CONVERTER, NAMESPACE, kube_version(load_manifest(root))),
                          text)


# --- S03-23 (#212 review): a writer change must be confirmed ------------------------------

# One case per line of stdin (values JSON); prints "ok" or "refused <message>" per case.
WRITER_PROBE_SCRIPT = r'''set -eu
export HELM_CACHE_HOME=/tmp/helm/cache HELM_CONFIG_HOME=/tmp/helm/config HELM_DATA_HOME=/tmp/helm/data
mkdir -p /tmp/probe
cp -R "$2/." /tmp/probe/
cp "$1/templates/_helpers.tpl" /tmp/probe/templates/_helpers.tpl
while IFS= read -r case; do
  if out=$(printf '%s\n' "$case" | helm template probe /tmp/probe -f - 2>&1); then
    echo ok
  else
    printf 'refused %s\n' "$(printf '%s' "$out" | tr '\n' ' ')"
  fi
done
'''
# The call postgres-ha.yaml must make, on a line of its own, before its first object.
WRITER_GUARD_CALL = ('{{- include "cirrus.postgresWriterChange" (dict "live" (lookup "v1" "Service" '
                     '$.Release.Namespace "cirrus-postgres") "writer" $writer "confirm" $ha.confirmWriterChange) }}')
# With HA off (#212 re-review) postgres.yaml always runs cirrus-postgres as the writer, so after a
# failover an upgrade without the ha block is refused, closed: no confirmation lets it through.
WRITER_GUARD_CALL_X1 = ('{{- include "cirrus.postgresWriterKept" (dict "live" (lookup "v1" "Service" '
                        '$.Release.Namespace "cirrus-postgres")) }}')
# Each PostgreSQL template and the call it must make.
WRITER_GUARD_CALLS = (('postgres-ha.yaml', WRITER_GUARD_CALL), ('postgres.yaml', WRITER_GUARD_CALL_X1))


def live_writer_service(name):
    """The live Service cirrus-postgres as lookup returns it, selecting member `name`."""
    return {'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': POSTGRES_WRITER, 'namespace': NAMESPACE},
            'spec': {'clusterIP': 'None', 'selector': {'app.kubernetes.io/name': name,
                                                       'app.kubernetes.io/instance': 'cirrus'}}}


_PRIMARY, _STANDBY = 'cirrus-postgres', 'cirrus-postgres-standby'
# (label, live Service or {} for none, declared writer, confirmWriterChange, None if accepted or the
# text the refusal must contain).
WRITER_CHANGE_CASES = (
    ('no live Service (fresh install, helm template, helm lint)', {}, _PRIMARY, '', None),
    ('no live Service, the standby declared', {}, _STANDBY, '', None),
    ('no live Service, a confirmation (nothing to compare)', {}, _STANDBY, f'{_PRIMARY} to {_STANDBY}', None),
    ('a routine upgrade: the live writer declared again', live_writer_service(_PRIMARY), _PRIMARY, '', None),
    ('after the declare: the promoted writer kept', live_writer_service(_STANDBY), _STANDBY, '', None),
    ('the declare step, confirmed', live_writer_service(_PRIMARY), _STANDBY, f'{_PRIMARY} to {_STANDBY}', None),
    ('promoting back, confirmed', live_writer_service(_STANDBY), _PRIMARY, f'{_STANDBY} to {_PRIMARY}', None),
    ('the review case: values that lost the promoted writer', live_writer_service(_STANDBY), _PRIMARY, '',
     f'selects {_STANDBY} as the writer, but these values declare {_PRIMARY}. '),
    ('the declare step without its confirmation', live_writer_service(_PRIMARY), _STANDBY, '',
     f'selects {_PRIMARY} as the writer, but these values declare {_STANDBY}. '),
    ('a change with the other direction confirmed', live_writer_service(_STANDBY), _PRIMARY,
     f'{_PRIMARY} to {_STANDBY}', f'selects {_STANDBY} as the writer, but these values declare {_PRIMARY}. '),
    ('a confirmation left in after the declare', live_writer_service(_STANDBY), _STANDBY,
     f'{_PRIMARY} to {_STANDBY}', 'but the writer does not change'),
    ('a live Service that selects no member by name', {'spec': {'selector': {'app': 'postgres'}}}, _PRIMARY, '',
     'selects no member by app.kubernetes.io/name'),
    ('a live Service without a selector', {'metadata': {'name': POSTGRES_WRITER}, 'spec': {}}, _PRIMARY, '',
     'selects no member by app.kubernetes.io/name'),
    # HA off (#212 re-review): declared writer None, postgres.yaml's cirrus.postgresWriterKept, which
    # ignores confirmWriterChange and fails closed while the live Service selects another member.
    ('HA off, no live Service (fresh install)', {}, None, '', None),
    ('HA off, a routine upgrade', live_writer_service(_PRIMARY), None, '', None),
    ('HA off after a failover: values without the ha block', live_writer_service(_STANDBY), None, '',
     f'selects {_STANDBY} as the writer, but HA is off'),
    ('HA off after a failover, even with a confirmation', live_writer_service(_STANDBY), None,
     f'{_STANDBY} to {_PRIMARY}', f'selects {_STANDBY} as the writer, but HA is off'),
    ('HA off, a live Service that selects no member by name', {'spec': {'selector': {'app': 'postgres'}}}, None,
     '', 'selects no member by app.kubernetes.io/name'),
)


def writer_guard_call_problems(text, name='postgres-ha.yaml', call=WRITER_GUARD_CALL):
    """The template `name` (its text) calls its writer guard with the live Service, as `call`, on a
    line of its own (not in a comment), before its first object."""
    lines = text.splitlines()
    helper = call.split('"')[1]
    if call not in lines:
        return [f'{name} must call {helper} with the live Service, as '
                f'{call}, on a line of its own (#212 review)']
    first = next((i for i, line in enumerate(lines) if line.strip() == '---'), len(lines))
    if lines.index(call) > first:
        return [f'{name} must call {helper} before its first object']
    return []


def writer_change_verdicts(root, cases):
    """cirrus.postgresWriterChange, from the chart's own _helpers.tpl, run in the pinned helm image on
    each (live Service or {}, declared writer, confirmation): 'ok' or 'refused <message>' per case."""
    text = ''.join(json.dumps({'live': live, 'writer': writer, 'confirm': confirm}) + '\n'
                   for live, writer, confirm in cases)
    status, out, err = helm_container(root, WRITER_PROBE_SCRIPT, (CHART, WRITER_PROBE), text)
    lines = out.splitlines()
    if status or len(lines) != len(cases):
        raise ValueError(f'writer-change probe (exit {status}, {len(lines)} of {len(cases)} cases): '
                         f'{err.strip()[-2000:]}')
    return lines


def writer_change_problems(root):
    """Every WRITER_CHANGE_CASES verdict is the expected one, and both PostgreSQL templates (HA on and
    off) call the helper."""
    problems = [problem for name, call in WRITER_GUARD_CALLS
                for problem in writer_guard_call_problems(
                    (Path(root) / CHART / 'templates' / name).read_text(encoding='utf-8'), name, call)]
    try:
        lines = writer_change_verdicts(root, [case[1:4] for case in WRITER_CHANGE_CASES])
    except ValueError as error:
        return problems + [str(error)]
    for (label, _, _, _, refusal), line in zip(WRITER_CHANGE_CASES, lines):
        if refusal is None and line != 'ok':
            problems.append(f'writer change "{label}" was refused: {line[:600]}')
        elif refusal is not None and not (line.startswith('refused ') and refusal in line):
            problems.append(f'writer change "{label}" was not refused for "{refusal}": {line[:600]}')
    return problems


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
    ('PostgreSQL TLS without a server Secret', 'helm', 'postgres.tls.serverSecret is required',
     {'postgres': {'tls': {'enabled': True, 'caConfigMap': 'cirrus-postgres-ca'}}}),
    ('PostgreSQL TLS without a CA', 'helm', 'postgres.tls.caConfigMap is required',
     {'postgres': {'tls': {'enabled': True, 'serverSecret': 'cirrus-postgres-tls'}}}),
    ('PostgreSQL TLS without the server', 'helm', 'postgres.tls.enabled requires postgres.enabled',
     {'postgres': {'enabled': False, 'tls': {'enabled': True, 'serverSecret': 'tls', 'caConfigMap': 'ca'}}}),
    ('single-instance PostgreSQL TLS with HA', 'helm', 'single instance only',
     {'ha': {'enabled': True}, 'postgres': {'tls': {'enabled': True, 'serverSecret': 'tls', 'caConfigMap': 'ca'}}}),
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
     {'services': {'students': {'secretEnv': {'CIRRUS_DB_PASSWORD': {'name': 'cirrus-students-db', 'key': None}}}}}),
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
    ('Attendance URL without its path', 'check', 'CIRRUS_ATTENDANCE_BASE_URL=\'https://192.0.2.10\' must end in',
     {'services': {'recognition-api': {'gatewayEnv': {'CIRRUS_ATTENDANCE_BASE_URL': None},
                                       'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'https://192.0.2.10'}}}}),
    # The read API's Attendance URL (#61 option A, #205 review): built from gateway.floatingIp too.
    ('Attendance URL by host name', 'check',
     "CIRRUS_ATTENDANCE_BASE_URL='https://gateway.example/api/v1/attendance' must name the gateway by its literal",
     {'services': {'recognition-api': {'gatewayEnv': {'CIRRUS_ATTENDANCE_BASE_URL': None},
                                       'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'https://gateway.example/api/v1/attendance'}}}}),
    ('Attendance URL on another address', 'check', 'release: the gateway URLs name 2 hosts',
     {'services': {'recognition-api': {'gatewayEnv': {'CIRRUS_ATTENDANCE_BASE_URL': None},
                                       'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'https://192.0.2.11/api/v1/attendance'}}}}),
    ('Attendance URL with a trailing slash', 'check', 'must be the gateway path /api/v1/attendance',
     {'services': {'recognition-api': {'gatewayEnv': {'CIRRUS_ATTENDANCE_BASE_URL': None},
                                       'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'https://192.0.2.10/api/v1/attendance/'}}}}),
    ('Attendance URL over http', 'check', "CIRRUS_ATTENDANCE_BASE_URL='http://192.0.2.10/api/v1/attendance' must be an https",
     {'services': {'recognition-api': {'gatewayEnv': {'CIRRUS_ATTENDANCE_BASE_URL': None},
                                       'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'http://192.0.2.10/api/v1/attendance'}}}}),
    ('Attendance URL on another port', 'check', "must use the gateway's port 443",
     {'services': {'recognition-api': {'gatewayEnv': {'CIRRUS_ATTENDANCE_BASE_URL': None},
                                       'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'https://192.0.2.10:8443/api/v1/attendance'}}}}),
    ('Attendance URL also set as env', 'helm', 'CIRRUS_ATTENDANCE_BASE_URL is set twice',
     {'services': {'recognition-api': {'env': {'CIRRUS_ATTENDANCE_BASE_URL': 'https://192.0.2.10/api/v1/attendance'}}}}),
    ('read API without the Attendance URL', 'check',
     'cirrus-recognition-api: missing settings its entry point reads: CIRRUS_ATTENDANCE_BASE_URL',
     {'services': {'recognition-api': {'gatewayEnv': None}}}),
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
    ('a role left out', 'check', 'differ from database/roles',
     {'databaseRoles': {'logins': {'recognition_api': None}}}),
    ('a role not in the catalogue', 'check', 'differ from database/roles',
     {'databaseRoles': {'logins': {'intruder': {'name': 'cirrus-intruder-db', 'key': 'dsn'}}}}),
    ('a role from another Secret', 'check', 'recognition_api reads Secret',
     {'databaseRoles': {'logins': {'recognition_api': {'name': 'cirrus-recognition-writer-db', 'key': 'dsn'}}}}),
    ('a service DSN moved, not its role', 'check', 'attendance_api reads Secret',
     {'services': {'attendance': {'credentialFiles': {'CIRRUS_DATABASE_DSN_FILE': {'name': 'cirrus-attendance-db-v2', 'key': 'dsn'}}}}}),
    # Notifications (issue #61): its start command, settings, DSN copy and role.
    ('notifications without its start command', 'check', 'cirrus-notifications: must run python3 -B -m services.notifications',
     {'services': {'notifications': {'command': None}}}),
    ('notifications in its local SQLite mode', 'check', 'cirrus-notifications: must run python3 -B -m services.notifications',
     {'services': {'notifications': {'command': ['python3', '-B', '-m', 'services.notifications.notifications'],
                                     'args': ['--bootstrap', 'cirrus-kafka:9092', '--db', '/tmp/n.db']}}}),
    ('notifications without its Kafka address', 'check', 'cirrus-notifications: missing settings its entry point reads: KAFKA_BOOTSTRAP_SERVERS',
     {'services': {'notifications': {'env': {'KAFKA_BOOTSTRAP_SERVERS': None}}}}),
    ('notifications without its DSN file', 'check', 'cirrus-notifications: missing settings its entry point reads: CIRRUS_NOTIFICATIONS_DSN_FILE',
     {'services': {'notifications': {'credentialFiles': None}}}),
    ('notifications DSN from a ConfigMap', 'check', 'CIRRUS_NOTIFICATIONS_DSN_FILE must be the credential-file copy',
     {'services': {'notifications': {'credentialFiles': None, 'configFiles': {
         'CIRRUS_NOTIFICATIONS_DSN_FILE': {'configMap': 'cirrus-notifications-db', 'key': 'dsn'}}}}}),
    ('notifications DSN as a secretEnv value', 'check', 'CIRRUS_NOTIFICATIONS_DSN_FILE must be the credential-file copy',
     {'services': {'notifications': {'credentialFiles': None, 'secretEnv': {
         'CIRRUS_NOTIFICATIONS_DSN_FILE': {'name': 'cirrus-notifications-db', 'key': 'dsn'}}}}}),
    ('notifications DSN as a plain path', 'check', 'CIRRUS_NOTIFICATIONS_DSN_FILE must be the credential-file copy',
     {'services': {'notifications': {'credentialFiles': None,
                                     'env': {'CIRRUS_NOTIFICATIONS_DSN_FILE': '/etc/cirrus/notifications.dsn'}}}}),
    ('notifications role left out', 'check', 'differ from database/roles',
     {'databaseRoles': {'logins': {'notifications_worker': None}}}),
    ('notifications DSN moved, not its role', 'check', 'notifications_worker reads Secret',
     {'services': {'notifications': {'credentialFiles': {'CIRRUS_NOTIFICATIONS_DSN_FILE': {
         'name': 'cirrus-notifications-db-v2', 'key': 'dsn'}}}}}),
    # Auth (S03-24, #61): its real entry point, its Keystone settings, never the demo.
    ('auth without its start command', 'check', 'cirrus-auth: must run python3 -B -m services.auth',
     {'services': {'auth': {'command': None}}}),
    ('auth in its synthetic demo', 'check', 'cirrus-auth: must run python3 -B -m services.auth',
     {'services': {'auth': {'args': ['--synthetic']}}}),
    ('auth with the fake identity mode', 'check', 'cirrus-auth: CIRRUS_AUTH_MODE must not be set',
     {'services': {'auth': {'env': {'CIRRUS_AUTH_MODE': 'fake'}}}}),
    ('auth without its bind host', 'check',
     'cirrus-auth: missing settings its entry point reads: CIRRUS_AUTH_BIND_HOST',
     {'services': {'auth': {'env': {'CIRRUS_AUTH_BIND_HOST': None}}}}),
    ('auth without the module scopes', 'check',
     'cirrus-auth: missing settings its entry point reads: CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE',
     {'services': {'auth': {'credentialFiles': {'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': None}}}}),
    ('auth given the service map', 'check', 'cirrus-auth: CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE must not be set',
     {'services': {'auth': {'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': {
         'name': 'cirrus-service-identities', 'key': 'service-identities.json'}}}}}),
    ('auth validation credential from a ConfigMap', 'check',
     'cirrus-auth/auth: CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE must be a credentialFiles copy',
     {'services': {'auth': {
         'credentialFiles': {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': None},
         'configFiles': {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': {'configMap': 'cirrus-keystone-validation',
                                                                        'key': 'credential.json'}}}}}),
    ('auth Keystone CA from key ca.pem', 'check',
     'cirrus-auth: volume "cfg-cirrus-keystone-ca-file" reads ConfigMap cirrus-keystone-ca with keys',
     {'services': {'auth': {'configFiles': {'CIRRUS_KEYSTONE_CA_FILE': {'key': 'ca.pem'}}}}}),
    ('auth bound to IPv6', 'check', "cirrus-auth: CIRRUS_AUTH_BIND_HOST='::' must be a host name or an IPv4 address",
     {'services': {'auth': {'env': {'CIRRUS_AUTH_BIND_HOST': '::'}}}}),
    ('auth probe timeout within 5 s', 'check', 'cirrus-auth/auth: readinessProbe timeoutSeconds must exceed 5 s',
     {'services': {'auth': {'probes': {'readinessProbe': {'timeoutSeconds': 5}}}}}),
    # Students (S03-24, #61): its entry point, the students_api DSN copy and the service map.
    ('students without its start command', 'check', 'cirrus-students: must run python3 -B -m services.students',
     {'services': {'students': {'command': None}}}),
    ('students without its project', 'helm', 'env CIRRUS_STUDENTS_PROJECT_ID is a deployment input',
     {'services': {'students': {'env': {'CIRRUS_STUDENTS_PROJECT_ID': ''}}}}),
    ('students without the service map', 'check',
     'cirrus-students: missing settings its entry point reads: CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE',
     {'services': {'students': {'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': None}}}}),
    ('students service map from a ConfigMap', 'check',
     'cirrus-students/students: CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE must be a credentialFiles copy',
     {'services': {'students': {
         'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': None},
         'configFiles': {'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE': {'configMap': 'cirrus-service-identities',
                                                                     'key': 'service-identities.json'}}}}}),
    ('students without the Keystone CA', 'check',
     'cirrus-students: missing settings its entry point reads: CIRRUS_KEYSTONE_CA_FILE',
     {'services': {'students': {'configFiles': None}}}),
    ('students Keystone CA from another ConfigMap', 'check',
     'cirrus-students/students: CIRRUS_KEYSTONE_CA_FILE must be key ca.crt of ConfigMap cirrus-keystone-ca',
     {'services': {'students': {'configFiles': {'CIRRUS_KEYSTONE_CA_FILE': {'configMap': 'cirrus-other-ca'}}}}}),
    ('students DSN from a ConfigMap', 'check', 'CIRRUS_STUDENTS_DSN_FILE must be the credential-file copy',
     {'services': {'students': {'credentialFiles': {'CIRRUS_STUDENTS_DSN_FILE': None}, 'configFiles': {
         'CIRRUS_STUDENTS_DSN_FILE': {'configMap': 'cirrus-students-db', 'key': 'dsn'}}}}}),
    ('students DSN as a secretEnv value', 'check', 'CIRRUS_STUDENTS_DSN_FILE must be the credential-file copy',
     {'services': {'students': {'credentialFiles': {'CIRRUS_STUDENTS_DSN_FILE': None}, 'secretEnv': {
         'CIRRUS_STUDENTS_DSN_FILE': {'name': 'cirrus-students-db', 'key': 'dsn'}}}}}),
    ('students DSN as a plain path', 'check', 'CIRRUS_STUDENTS_DSN_FILE must be the credential-file copy',
     {'services': {'students': {'credentialFiles': {'CIRRUS_STUDENTS_DSN_FILE': None},
                                'env': {'CIRRUS_STUDENTS_DSN_FILE': '/etc/cirrus/students.dsn'}}}}),
    ('students DSN moved, not its role', 'check', 'students_api reads Secret',
     {'services': {'students': {'credentialFiles': {'CIRRUS_STUDENTS_DSN_FILE': {
         'name': 'cirrus-students-db-v2', 'key': 'dsn'}}}}}),
    ('students_api role left out', 'check', 'differ from database/roles',
     {'databaseRoles': {'logins': {'students_api': None}}}),
    ('students with a libpq variable', 'check', 'cirrus-students: PGHOST must not be set',
     {'services': {'students': {'env': {'PGHOST': 'cirrus-postgres'}}}}),
    ('students bound to IPv6', 'check',
     "cirrus-students: CIRRUS_STUDENTS_BIND_HOST='::' must be a host name or an IPv4 address",
     {'services': {'students': {'env': {'CIRRUS_STUDENTS_BIND_HOST': '::'}}}}),
    ('students probe at the default 1 s timeout', 'check',
     'cirrus-students/students: readinessProbe timeoutSeconds must exceed 5 s',
     {'services': {'students': {'probes': {'readinessProbe': {'timeoutSeconds': None}}}}}),
    ('students without a readiness probe', 'check',
     'cirrus-students/students: needs a readinessProbe on GET /healthz',
     {'services': {'students': {'probes': None}}}),
    ('students restarted by a liveness probe', 'check', 'cirrus-students/students: no livenessProbe',
     {'services': {'students': {'probes': {'livenessProbe': {'httpGet': {'path': '/healthz', 'port': 'http'}}}}}}),
    # Attendance HTTP (S03-24, #61, #202): the factory command, the gateway by its floating IP
    # and its CA, the service credential, readiness on /healthz, and never the finalizer login.
    ('attendance in the legacy photo-only mode', 'check', 'cirrus-attendance: must run python3 -B -m services.attendance',
     {'services': {'attendance': {'command': None, 'args': []}}}),
    ('attendance running the outbox mode', 'check', 'cirrus-attendance: must run python3 -B -m services.attendance',
     {'services': {'attendance': {'args': ['--factory', 'services.attendance.runtime_factory:attendance_config',
                                           '--mode', 'outbox']}}}),
    ('attendance with the finalizer factory', 'check', 'cirrus-attendance: must run python3 -B -m services.attendance',
     {'services': {'attendance': {'args': ['--factory', 'services.attendance.runtime_factory:finalizer_config',
                                           '--mode', 'http', '--bind', '0.0.0.0', '--port', '8080']}}}),
    ('attendance --port apart from its Service port', 'check',
     'cirrus-attendance/attendance: --port 8080 must be its http containerPort 8083',
     {'services': {'attendance': {'port': 8083}}}),
    ('floating IP left out', 'helm', 'gateway.floatingIp is a deployment input',
     {'gateway': {'floatingIp': ''}}),
    ('floating IP as a host name', 'helm', 'must be a literal IPv4 or IPv6 address',
     {'gateway': {'floatingIp': 'gateway.example'}}),
    ('floating IP out of range', 'helm', 'must be a literal IPv4 or IPv6 address',
     {'gateway': {'floatingIp': '192.0.2.256'}}),
    # The template's IPv6 pattern is loose on purpose; the check parses the address.
    ('floating IP with a port', 'check',
     "CIRRUS_STUDENTS_BASE_URL='https://[192.0.2.10:443]/api/v1/students' is not a URL with a literal IP",
     {'gateway': {'floatingIp': '192.0.2.10:443'}}),
    ('floating IP as a malformed IPv6', 'check',
     "CIRRUS_RECOGNITION_BASE_URL='https://[2001:db8:::1]/api/v1/recognition' is not a URL with a literal IP",
     {'gateway': {'floatingIp': '2001:db8:::1'}}),
    ('Students URL over http', 'check', "CIRRUS_STUDENTS_BASE_URL='http://192.0.2.10/api/v1/students' must be an https:// URL",
     {'services': {'attendance': {'gatewayEnv': {'CIRRUS_STUDENTS_BASE_URL': None},
                                  'env': {'CIRRUS_STUDENTS_BASE_URL': 'http://192.0.2.10/api/v1/students'}}}}),
    ('Students URL by host name', 'check', 'CIRRUS_STUDENTS_BASE_URL=\'https://gateway.example/api/v1/students\' must name',
     {'services': {'attendance': {'gatewayEnv': {'CIRRUS_STUDENTS_BASE_URL': None},
                                  'env': {'CIRRUS_STUDENTS_BASE_URL': 'https://gateway.example/api/v1/students'}}}}),
    ('Recognition URL on another address', 'check', 'cirrus-attendance/attendance: the gateway URLs name 2 hosts',
     {'services': {'attendance': {'gatewayEnv': {'CIRRUS_RECOGNITION_BASE_URL': None},
                                  'env': {'CIRRUS_RECOGNITION_BASE_URL': 'https://192.0.2.11/api/v1/recognition'}}}}),
    ('Recognition URL without its gateway path', 'check', 'must be the gateway path /api/v1/recognition',
     {'services': {'attendance': {'gatewayEnv': {'CIRRUS_RECOGNITION_BASE_URL': '/api/v1/recognitions'}}}}),
    ('gateway URL path outside /api/v1', 'helm', 'gatewayEnv',
     {'services': {'attendance': {'gatewayEnv': {'CIRRUS_STUDENTS_BASE_URL': '//evil.example/api/v1/students'}}}}),
    ('gateway URL also set as env', 'helm', 'CIRRUS_STUDENTS_BASE_URL is set twice',
     {'services': {'attendance': {'env': {'CIRRUS_STUDENTS_BASE_URL': 'https://192.0.2.10/api/v1/students'}}}}),
    ('attendance without the Students URL', 'check',
     'cirrus-attendance: missing settings its entry point reads: CIRRUS_STUDENTS_BASE_URL',
     {'services': {'attendance': {'gatewayEnv': {'CIRRUS_STUDENTS_BASE_URL': None}}}}),
    ('dependency CA from the Keystone CA', 'check',
     'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE must be key ca.pem of ConfigMap cirrus-gateway-ca',
     {'services': {'attendance': {'configFiles': {'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE': {
         'configMap': 'cirrus-keystone-ca', 'key': 'ca.crt'}}}}}),
    ('dependency CA from another key', 'check',
     'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE must be key ca.pem of ConfigMap cirrus-gateway-ca',
     {'services': {'attendance': {'configFiles': {'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE': {'key': 'tls.crt'}}}}}),
    ('attendance without the dependency CA', 'check',
     'cirrus-attendance: missing settings its entry point reads: CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE',
     {'services': {'attendance': {'configFiles': {'CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE': None}}}}),
    ('attendance without its service credential', 'check',
     'cirrus-attendance: missing settings its entry point reads: CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE',
     {'services': {'attendance': {'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': None}}}}),
    ('attendance service credential from a ConfigMap', 'check',
     'cirrus-attendance/attendance: CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE must be a credentialFiles copy',
     {'services': {'attendance': {
         'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': None},
         'configFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': {'configMap': 'cirrus-attendance-keystone',
                                                                     'key': 'credential.json'}}}}}),
    ('attendance given the finalizer DSN', 'check',
     'cirrus-attendance: CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE must not be set',
     {'services': {'attendance': {'credentialFiles': {'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE': {
         'name': 'cirrus-attendance-finalizer-db', 'key': 'dsn'}}}}}),
    ('attendance holding the finalizer login by another name', 'check',
     'cirrus-attendance: mounts Secret cirrus-attendance-finalizer-db, the database login of cirrus-attendance-finalizer',
     {'services': {'attendance': {'credentialFiles': {'CIRRUS_SPARE_DSN_FILE': {
         'name': 'cirrus-attendance-finalizer-db', 'key': 'dsn'}}}}}),
    ('attendance with a libpq variable', 'check', 'cirrus-attendance: PGHOST must not be set',
     {'services': {'attendance': {'env': {'PGHOST': 'cirrus-postgres'}}}}),
    ('attendance probe timeout within 5 s', 'check',
     'cirrus-attendance/attendance: readinessProbe timeoutSeconds must exceed 5 s',
     {'services': {'attendance': {'probes': {'readinessProbe': {'timeoutSeconds': 5}}}}}),
    ('attendance without a readiness probe', 'check',
     'cirrus-attendance/attendance: needs a readinessProbe on GET /healthz',
     {'services': {'attendance': {'probes': None}}}),
    ('attendance restarted by a liveness probe', 'check', 'cirrus-attendance/attendance: no livenessProbe',
     {'services': {'attendance': {'probes': {'livenessProbe': {'httpGet': {'path': '/healthz', 'port': 'http'}}}}}}),
    # The finalizer (S03-24, #202): its own login and the broker, nothing else, one replica.
    ('finalizer left out', 'check', 'attendance_finalizer is the login of cirrus-attendance-finalizer, which is not rendered',
     {'services': {'attendance-finalizer': {'enabled': False}}}),
    ('finalizer without its start command', 'check',
     'cirrus-attendance-finalizer: must run python3 -B -m services.attendance',
     {'services': {'attendance-finalizer': {'command': None}}}),
    ('finalizer in HTTP mode', 'check', 'cirrus-attendance-finalizer: must run python3 -B -m services.attendance',
     {'services': {'attendance-finalizer': {'args': ['--factory', 'services.attendance.runtime_factory:finalizer_config',
                                                     '--mode', 'http']}}}),
    ('finalizer with the HTTP DSN', 'check',
     'cirrus-attendance-finalizer/attendance-finalizer: takes only CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE',
     {'services': {'attendance-finalizer': {'credentialFiles': {'CIRRUS_DATABASE_DSN_FILE': {
         'name': 'cirrus-attendance-db', 'key': 'dsn'}}}}}),
    ('finalizer with a Keystone credential', 'check',
     'cirrus-attendance-finalizer/attendance-finalizer: takes only CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE',
     {'services': {'attendance-finalizer': {'credentialFiles': {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': {
         'name': 'cirrus-keystone-validation', 'key': 'credential.json'}}}}}),
    ('finalizer with the Swift credential', 'check',
     'cirrus-attendance-finalizer: CIRRUS_SWIFT_CREDENTIAL_FILE must not be set: the Attendance finalizer refuses',
     {'services': {'attendance-finalizer': {'credentialFiles': {'CIRRUS_SWIFT_CREDENTIAL_FILE': {
         'name': 'cirrus-attendance-swift', 'key': 'credential.json'}}}}}),
    ('finalizer with the Attendance service credential', 'check',
     'cirrus-attendance-finalizer: CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE must not be set: the Attendance finalizer',
     {'services': {'attendance-finalizer': {'credentialFiles': {'CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE': {
         'name': 'cirrus-attendance-keystone', 'key': 'credential.json'}}}}}),
    ('finalizer with the Keystone CA', 'check',
     'cirrus-attendance-finalizer/attendance-finalizer: takes only CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE',
     {'services': {'attendance-finalizer': {'configFiles': {'CIRRUS_KEYSTONE_CA_FILE': {
         'configMap': 'cirrus-keystone-ca', 'key': 'ca.crt'}}}}}),
    ('finalizer with a Swift setting', 'check',
     'cirrus-attendance-finalizer/attendance-finalizer: takes only CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE',
     {'services': {'attendance-finalizer': {'env': {'CIRRUS_SWIFT_STORAGE_URL': 'https://swift.fixture.invalid/v1'}}}}),
    ('finalizer with a Secret value', 'check',
     'cirrus-attendance-finalizer/attendance-finalizer: takes only CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE',
     {'services': {'attendance-finalizer': {'secretEnv': {'CIRRUS_SWIFT_KEY': {
         'name': 'cirrus-attendance-swift', 'key': 'credential.json'}}}}}),
    ('finalizer with a libpq variable', 'check', 'cirrus-attendance-finalizer: PGPASSFILE must not be set',
     {'services': {'attendance-finalizer': {'env': {'PGPASSFILE': '/tmp/pgpass'}}}}),
    ('finalizer with a model volume', 'check',
     'cirrus-attendance-finalizer: volume "model-cache" is not one of its own settings',
     {'services': {'attendance-finalizer': {'modelCache': {'claimName': 'cirrus-recognition-models'}}}}),
    ('finalizer with two replicas', 'check', 'cirrus-attendance-finalizer: runs exactly one replica',
     {'services': {'attendance-finalizer': {'replicas': 2}}}),
    ('finalizer with a port and Service', 'check', 'cirrus-attendance-finalizer: serves nothing',
     {'services': {'attendance-finalizer': {'port': 8080}}}),
    ('finalizer without the Kafka CA', 'check',
     'cirrus-attendance-finalizer: missing settings its entry point reads: CIRRUS_KAFKA_CA_FILE',
     {'services': {'attendance-finalizer': {'configFiles': None}}}),
    ('finalizer DSN from a ConfigMap', 'check', 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE must be the credential-file copy',
     {'services': {'attendance-finalizer': {'credentialFiles': None, 'configFiles': {
         'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE': {'configMap': 'cirrus-attendance-finalizer-db', 'key': 'dsn'},
         'CIRRUS_KAFKA_CA_FILE': {'configMap': 'cirrus-kafka-ca', 'key': 'ca.pem'}}}}}),
    ('finalizer DSN moved, not its role', 'check', 'attendance_finalizer reads Secret',
     {'services': {'attendance-finalizer': {'credentialFiles': {'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE': {
         'name': 'cirrus-attendance-finalizer-db-v2', 'key': 'dsn'}}}}}),
    ('finalizer holding the HTTP login by another name', 'check',
     'cirrus-attendance-finalizer: mounts Secret cirrus-attendance-db, the database login of cirrus-attendance',
     {'services': {'attendance-finalizer': {'credentialFiles': {'CIRRUS_SPARE_DSN_FILE': {
         'name': 'cirrus-attendance-db', 'key': 'dsn'}}}}}),
    ('finalizer on the recognition guest', 'check', 'cirrus-attendance-finalizer: nodeSelector',
     {'services': {'attendance-finalizer': {'pool': 'recognition'}}}),
    # Each role from its agreed Secret (#61).
    ('attendance_finalizer from another Secret', 'check', 'attendance_finalizer reads Secret',
     {'databaseRoles': {'logins': {'attendance_finalizer': {'name': 'cirrus-attendance-db', 'key': 'dsn'}}}}),
    ('Kafka without TLS settings', 'helm', 'tls',
     {'kafka': {'tls': None}}),
    ('Kafka keystore without key', 'helm', 'kafka/tls/keystoreRef',
     {'kafka': {'tls': {'keystoreRef': {'key': None}}}}),
    ('a Kafka client without the CA', 'check', 'cirrus-notifications/notifications: Kafka client without',
     {'services': {'notifications': {'configFiles': None}}}),
    ('a Kafka client trusting another CA', 'check', 'CIRRUS_KAFKA_CA_FILE must be key ca.pem of ConfigMap cirrus-kafka-ca',
     {'services': {'recognition': {'configFiles': {'CIRRUS_KAFKA_CA_FILE': {'configMap': 'cirrus-other-ca'}}}}}),
    ('broker CA moved, KEDA left behind', 'check', 'TriggerAuthentication',
     {'kafka': {'tls': {'ca': {'configMap': 'cirrus-kafka-ca-v2'}}},
      'services': {s: {'configFiles': {'CIRRUS_KAFKA_CA_FILE': {'configMap': 'cirrus-kafka-ca-v2'}}}
                   for s in ('attendance', 'attendance-finalizer', 'notifications', 'recognition')}}),
    ('roles Job turned off', 'check', 'the database roles Job must be rendered',
     {'databaseRoles': {'enabled': False}}),
    # teacher-web (S03-24): rendered, so neither dropped nor reserved as well.
    ('teacher-web left out', 'check', 'cirrus-teacher-web: placed on cirrus-general',
     {'services': {'teacher-web': {'enabled': False}}}),
    ('teacher-web reserved and rendered', 'check', 'teacher-web is reserved and also rendered',
     {'reservations': {'teacher-web': {'pool': 'general', 'cpu': '50m', 'memory': '128Mi'}}}),
    ('teacher-web without an image', 'helm', 'services/teacher-web',
     {'services': {'teacher-web': {'image': None}}}),
    ('teacher-web without limits', 'helm', 'services/teacher-web/resources/limits',
     {'services': {'teacher-web': {'resources': {'limits': {'cpu': None}}}}}),
    ('teacher-web over budget', 'check', 'pool general: memory limits',
     {'services': {'teacher-web': {'resources': {'limits': {'memory': '5Gi'}}}}}),
    ('teacher-web on the recognition guest', 'check', 'cirrus-teacher-web: nodeSelector',
     {'services': {'teacher-web': {'pool': 'recognition'}}}),
    ('teacher-web with a runtime setting', 'check', 'cirrus-teacher-web/teacher-web: holds no setting',
     {'services': {'teacher-web': {'env': {'VITE_KEYSTONE_PROJECT_ID': 'x'}}}}),
    ('teacher-web with a Secret', 'check', 'cirrus-teacher-web/teacher-web: holds no setting',
     {'services': {'teacher-web': {'secretEnv': {'CIRRUS_DB_PASSWORD': {'name': 'cirrus-x', 'key': 'k'}}}}}),
    ('teacher-web with a credential file', 'check', 'cirrus-teacher-web: exactly one container',
     {'services': {'teacher-web': {'credentialFiles': {'CIRRUS_X_FILE': {'name': 'cirrus-x', 'key': 'k'}}}}}),
    ('teacher-web with a ConfigMap', 'check', 'must be an emptyDir',
     {'services': {'teacher-web': {'configFiles': {'CIRRUS_X_FILE': {'configMap': 'cirrus-x', 'key': 'k'}}}}}),
    ('teacher-web on another port', 'check', 'cirrus-teacher-web/teacher-web: ports',
     {'services': {'teacher-web': {'port': 80}}}),
    ('teacher-web without a readiness probe', 'check', 'needs a readinessProbe on GET /healthz',
     {'services': {'teacher-web': {'probes': None}}}),
    ('teacher-web as another user', 'check', 'cirrus-teacher-web: runs as 10002:10001',
     {'serviceSecurity': {'runAsUser': 10002}}),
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
    ('Keystone CA from key ca.pem', 'check',
     'cirrus-attendance: volume "cfg-cirrus-keystone-ca-file" reads ConfigMap cirrus-keystone-ca with keys',
     {'services': {'attendance': {'configFiles': {'CIRRUS_KEYSTONE_CA_FILE': {'key': 'ca.pem'}}}}}),
    ('Keystone CA from another ConfigMap', 'check',
     'cirrus-recognition-api/recognition-api: CIRRUS_KEYSTONE_CA_FILE must be key ca.crt of ConfigMap cirrus-keystone-ca',
     {'services': {'recognition-api': {'configFiles': {'CIRRUS_KEYSTONE_CA_FILE': {'configMap': 'cirrus-other-ca'}}}}}),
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


def deep_merge(base, change):
    """A copy of base with change merged in, as helm merges values (None deletes a key in helm)."""
    merged = dict(base)
    for key, value in change.items():
        merged[key] = deep_merge(merged[key], value) if isinstance(value, dict) and isinstance(merged.get(key), dict) \
            else value
    return merged


def ha_overlay(root, change=None):
    """The HA fixture overlay (HA_VALUES) with an optional change merged in."""
    overlay = json.loads((Path(root) / HA_VALUES).read_text(encoding='utf-8'))
    overlay.pop('_comment', None)
    return deep_merge(overlay, change or {})


# S03-23: valid HA values that must pass, and bad copies of the HA overlay, as MUTATIONS.
HA_ACCEPTED = (
    ('HA overlay as committed', {}),
    ('HA with the standby fenced', {'ha': {'postgres': {'fenced': ['cirrus-postgres-standby']}}}),
    ('HA fencing step: the writer fenced, no PostgreSQL Job rendered',
     {'ha': {'postgres': {'fenced': ['cirrus-postgres']}}}),
    ('HA after a promotion: the standby declared the writer, the old writer fenced',
     {'ha': {'postgres': {'writer': 'cirrus-postgres-standby', 'fenced': ['cirrus-postgres']}}}),
    ('HA after the rebuild: the standby the writer, both members up',
     {'ha': {'postgres': {'writer': 'cirrus-postgres-standby'}}}),
    ('HA declare step with its confirmation (no live cluster here, so nothing to compare)',
     {'ha': {'postgres': {'writer': 'cirrus-postgres-standby', 'fenced': ['cirrus-postgres'],
                          'confirmWriterChange': 'cirrus-postgres to cirrus-postgres-standby'}}}),
)
HA_MUTATIONS = (
    ('HA replication factor below ha-data', 'check', 'KAFKA_DEFAULT_REPLICATION_FACTOR is 2, must be 3',
     {'ha': {'kafka': {'replicationFactor': 2}}}),
    ('HA topics at the old replication factor', 'check', 'cirrus-kafka-topics: replication factor must be 3',
     {'ha': {'kafka': {'replicationFactor': 2}}}),
    ('HA min.insync.replicas 1', 'check', 'KAFKA_MIN_INSYNC_REPLICAS is 1, must be 2',
     {'ha': {'kafka': {'minInsyncReplicas': 1}}}),
    ('HA topics without min.insync.replicas 2', 'check', 'cirrus-kafka-topics: topic config',
     {'ha': {'kafka': {'minInsyncReplicas': 1}}}),
    ('HA Kafka PDB below min.insync.replicas', 'check', 'keeps 1 of 3 pods, below 2',
     {'ha': {'kafka': {'maxUnavailable': 2}}}),
    ('HA Kafka PDB that leaves no broker', 'helm', 'maxUnavailable must leave at least one broker',
     {'ha': {'kafka': {'maxUnavailable': 3}}}),
    ('HA min.insync.replicas above the replication factor', 'helm', 'minInsyncReplicas exceeds replicationFactor',
     {'ha': {'kafka': {'minInsyncReplicas': 4}}}),
    ('HA with two brokers', 'helm', '/ha/kafka/replicas', {'ha': {'kafka': {'replicas': 2}}}),
    ('HA without the broker keystore', 'helm', 'keystoreRef', {'kafka': {'tls': {'keystoreRef': None}}}),
    ('HA PostgreSQL PDB that blocks every eviction', 'helm', 'minAvailable prevents every voluntary eviction',
     {'ha': {'postgres': {'minAvailable': 2}}}),
    ('HA writer not a member', 'helm', '/ha/postgres/writer',
     {'ha': {'postgres': {'writer': 'cirrus-postgres-0'}}}),
    ('HA replication login a service role', 'check', 'is a service role',
     {'ha': {'postgres': {'replicationUser': 'attendance_api'}}}),
    ('HA both members fenced', 'helm', '/ha/postgres/fenced',
     {'ha': {'postgres': {'fenced': ['cirrus-postgres', 'cirrus-postgres-standby']}}}),
    ('HA PostgreSQL without its CA', 'helm', '/ha/postgres/tls', {'ha': {'postgres': {'tls': {'ca': None}}}}),
    ('HA replication login not a role name', 'helm', '/ha/postgres/replicationUser',
     {'ha': {'postgres': {'replicationUser': 'Cirrus Replication'}}}),
    ('HA writer change confirmed with a free-form value', 'helm', '/ha/postgres/confirmWriterChange',
     {'ha': {'postgres': {'confirmWriterChange': 'yes'}}}),
    ('HA window with the applications back', 'check', 'pool general: memory limits',
     {'services': {'attendance': {'replicas': 3}}}),
)
# ha.* is not read while ha.enabled is false: these values, all valid, must change nothing.
HA_OFF_VALUES = {'ha': {'enabled': False,
                        'kafka': {'replicationFactor': 2, 'minInsyncReplicas': 1, 'maxUnavailable': 2,
                                  'heapOpts': '-Xmx1m', 'probeHeapOpts': '-Xmx1m'},
                        'postgres': {'writer': 'cirrus-postgres-standby', 'fenced': ['cirrus-postgres'],
                                     'replicationUser': 'other', 'minAvailable': 1, 'walKeepSize': '1MB',
                                     'confirmWriterChange': 'cirrus-postgres to cirrus-postgres-standby'}}}


def rendered(root, values=VALUES, override=None):
    status, out, err = helm(root, values, override)
    if status:
        raise ValueError(f'helm (exit {status}): {err.strip()[-2000:]}')
    return parse_converted(out)


def transition_problems(root, values=VALUES):
    """check_ha_transition between the x1 render of `values` and the same with the HA overlay."""
    try:
        return check_ha_transition(rendered(root, values), rendered(root, values, ha_overlay(root)))
    except ValueError as error:
        return [str(error)]


def ha_self_test(root):
    """S03-23: the HA overlay passes, every bad copy of it is refused, and with ha off the
    render is byte for byte the same whatever ha.* holds."""
    problems = []
    for label, change in HA_ACCEPTED:
        stage, found = render_and_check(root, override=ha_overlay(root, change))
        if found:
            problems.append(f'{label} fails ({stage}): ' + '; '.join(found)[:2000])
        else:
            print(f'  accepted as expected: {label}')
    for label, expected, reason, change in HA_MUTATIONS:
        stage, found = render_and_check(root, override=ha_overlay(root, change))
        if not found:
            problems.append(f'bad copy "{label}" was accepted')
        elif stage != expected or not any(reason in problem for problem in found):
            problems.append(f'bad copy "{label}" was rejected by {stage} without "{reason}" '
                            f'(expected {expected}): {found[0][:500]}')
        else:
            print(f'  rejected as expected ({stage}): {label}')
    found = writer_change_problems(root)
    problems += found
    if not found:
        print(f'  writer change: {len(WRITER_CHANGE_CASES)} cases accepted or refused as expected')
    problems += [f'x1 to HA: {problem}' for problem in transition_problems(root)]
    plain, off = helm(root), helm(root, override=HA_OFF_VALUES)
    if plain[0] or off[0] or plain[1] != off[1]:
        problems.append('with ha.enabled false the render depends on ha.* values '
                        f'(exit {plain[0]}/{off[0]}, identical {plain[1] == off[1]})')
    else:
        print('  ha off: the render is identical whatever ha.* holds')
    return problems


def self_test(root):
    problems = []
    stage, found = render_and_check(root)
    if found:
        problems.append(f'baseline fixture fails ({stage}): ' + '; '.join(found))
    status, out, err = helm(root, override=(Path(root) / POSTGRES_TLS_FIXTURE).read_text(encoding='utf-8'))
    if status:
        problems.append(f'PostgreSQL TLS fixture fails (helm): {err[-1000:]}')
    else:
        docs = parse_converted(out)
        if not postgres_hba(docs):
            problems.append('PostgreSQL TLS fixture did not enable the TLS-only server')
        problems += check_manifests(root, docs)
    for label, expected, reason, override in MUTATIONS:
        stage, found = render_and_check(root, override=override)
        if not found:
            problems.append(f'bad copy "{label}" was accepted')
        elif stage != expected or not any(reason in problem for problem in found):
            problems.append(f'bad copy "{label}" was rejected by {stage} without "{reason}" '
                            f'(expected {expected}): {found[0][:500]}')
        else:
            print(f'  rejected as expected ({stage}): {label}')
    problems += ha_self_test(root)
    import release_values  # noqa: E402  (S03-24: the release values template, filled and not)
    problems += release_values.self_test()
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--values', default=VALUES, help='values file, relative to the root')
    parser.add_argument('--release', action='store_true', help='reject placeholder images')
    parser.add_argument('--self-test', action='store_true', help='also prove each bad copy is rejected')
    parser.add_argument('--ha', action='store_true', help=f'render with the S03-23 HA overlay ({HA_VALUES}) on top')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    problems = check_fixture_files(root)
    _, found = render_and_check(root, args.values, override=ha_overlay(root) if args.ha else None,
                                release=args.release)
    problems += found
    if args.ha:
        problems += [f'x1 to HA: {problem}' for problem in transition_problems(root, args.values)]
        problems += writer_change_problems(root)
    if args.self_test:
        problems += self_test(root)
    print('\n'.join(problems) if problems else
          'PASS: helm lint and template; pinned images, limits, hardening, secret references, placement')
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
