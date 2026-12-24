"""R1 REST walkthrough: synthetic identities shared by every local service process.

LOCAL REHEARSAL ONLY. This is a stand-in for Keystone token validation, in the
same role as tests/integration/checkpoint1_identity.py: it maps per-run random
bearer tokens to fixed synthetic grants. It is not Keystone, issues nothing and
must never be wired into a deployment. The stack runner writes the token file
(owner-only, mode 0600) and removes it at cleanup.

Also provides `attendance_config`, the trusted factory that
`python -m services.attendance --factory` loads, and `HandOffProducer`, the
STAND-IN photo producer that Attendance's own dispatcher publishes through.
"""
import base64
import http.client
import json
import os
import stat

from services.auth.policy import Identity

SELF = frozenset({'auth.self.read', 'auth.access-check'})
TEACHER_MODULE = frozenset({
    'students.read', 'students.roster.read', 'recognition.read', 'attendance.create', 'attendance.read',
    'attendance.upload', 'attendance.reconcile', 'attendance.review', 'attendance.finalize', 'attendance.export',
})
# Attendance's outbound service identity: exactly what clients.Dependencies needs.
ATTENDANCE_SERVICE_MODULE = frozenset({'students.roster.read', 'recognition.read'})
# The Recognition API reads sessions and photos through Attendance's REST API.
RECOGNITION_SERVICE_MODULE = frozenset({'attendance.read'})


def identities(project_id, module_id):
    return {
        'teacher': Identity('synthetic-teacher', project_id, frozenset({'teacher'}), True, SELF,
                            module_permissions={module_id: TEACHER_MODULE}),
        'admin': Identity('synthetic-admin', project_id, frozenset({'admin'}), True, SELF,
                          project_permissions=frozenset({'students.manage'}),
                          module_permissions={module_id: frozenset({'students.read', 'students.manage'})}),
        'attendance-service': Identity('synthetic-attendance-service', project_id, frozenset({'worker'}), False,
                                       module_permissions={module_id: ATTENDANCE_SERVICE_MODULE}),
        'recognition-service': Identity('synthetic-recognition-service', project_id, frozenset({'worker'}), False,
                                        module_permissions={module_id: RECOGNITION_SERVICE_MODULE}),
    }


def _private_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError('the R1 identity file must be an owner-only regular file')
        with os.fdopen(fd, 'r', encoding='utf-8', closefd=False) as handle:
            return json.load(handle)
    finally:
        os.close(fd)


def run_config():
    return _private_json(os.environ['CIRRUS_R1_RUN_FILE'])


class RunValidator:
    """Token -> synthetic Identity for this run; unknown tokens are rejected."""

    def __init__(self, config):
        known = identities(config['project_id'], config['module_id'])
        self._tokens = {config['tokens'][name]: identity for name, identity in known.items()}

    def validate(self, credential):
        return self._tokens.get(credential)


def validator():
    return RunValidator(run_config())


class HandOffProducer:
    """STAND-IN for a Kafka producer: `produce` queues, `flush` POSTs each record to the
    local broker stand-in (r1_worker) and reports delivery from its reply. Not Kafka."""

    def __init__(self, origin):
        self._address = origin.removeprefix('http://').split(':')
        self._pending = []

    def produce(self, topic, key, value, on_delivery):
        self._pending.append((topic, key, value, on_delivery))

    def flush(self, timeout):
        pending, self._pending = self._pending, []
        for topic, key, value, on_delivery in pending:
            body = json.dumps({'topic': topic, 'key': base64.b64encode(key).decode(),
                               'value': base64.b64encode(value).decode()})
            connection = http.client.HTTPConnection(self._address[0], int(self._address[1]), timeout=timeout)
            try:
                connection.request('POST', '/deliver', body, {'Content-Type': 'application/json'})
                status = connection.getresponse().status
            except OSError:
                status = None
            finally:
                connection.close()
            on_delivery(None if status == 204 else f'stand-in broker returned {status}', None)
        return 0


def attendance_config():
    """Attendance runtime factory: connect, validator, project_id, dependencies, upload_service, photo_producer."""
    from infrastructure.swift.http_adapter import SwiftObjectAdapter
    from services.attendance import runtime_store, store
    from services.attendance.clients import Dependencies, RestClient
    from services.attendance.photos import PhotoUploadService

    config = run_config()
    attendance_bearer = config['tokens']['attendance-service']
    dependencies = Dependencies(
        RestClient(config['origins']['students'], lambda: attendance_bearer, synthetic_http=True),
        RestClient(config['origins']['recognition'], lambda: attendance_bearer, synthetic_http=True),
    )
    upload_service = None
    swift = config.get('swift')
    if swift:
        writer = SwiftObjectAdapter.from_credential_file(
            swift['credential_file'], container=swift['container'], actor='attendance-uploader',
            max_photo_bytes=10 * 1024 * 1024, storage_url=swift['storage_url'],
            project_id=config['project_id'], cafile=swift['ca_file'], allow_tempauth=True,
        )
        upload_service = PhotoUploadService(
            connect=store.postgres_connector(config['dsn']), writer=writer,
            project_id=config['project_id'], container=swift['container'],
            max_photo_bytes=10 * 1024 * 1024, retention_seconds=3600,
        )
    return {
        'connect': runtime_store.postgres_connector(config['dsn']),
        'validator': validator(),
        'project_id': config['project_id'],
        'dependencies': dependencies,
        'upload_service': upload_service,
        'photo_producer': HandOffProducer(config['broker']) if upload_service else None,
    }
