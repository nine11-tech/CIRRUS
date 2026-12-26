"""Production Attendance factories for the S03-24 HTTP and finalization processes."""
import os
from urllib.parse import urlsplit

from infrastructure.swift.http_adapter import SwiftObjectAdapter
from services import kafka_tls, libpq_env, startup
from services.auth.http import valid_id
from services.auth.keystone import live_attendance_validator
from services.auth.service_token import service_token_provider
from .clients import Dependencies, RestClient
from .finalization_outbox import KafkaPublisher
from .photos import PhotoUploadService
from .runtime_store import postgres_connector


def _database(setting, role):
    from psycopg import ProgrammingError
    from psycopg.conninfo import conninfo_to_dict

    if libpq_env.set_variables(os.environ):
        raise startup.StartupError('libpq environment overrides are not allowed')
    dsn = startup.private_line(setting)
    try:
        fields = conninfo_to_dict(dsn)
    except ProgrammingError:
        raise startup.StartupError('invalid configured database DSN') from None
    if (any(not fields.get(key) for key in ('host', 'dbname', 'user', 'password'))
            or any(key in fields for key in ('service', 'servicefile', 'passfile'))
            or fields['user'] != role):
        raise startup.StartupError('database DSN must explicitly select the dedicated role and connection')
    return postgres_connector(dsn)


def _number(setting, maximum):
    value = startup.required(setting)
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise startup.StartupError(f'{setting} must be a positive integer')
    number = int(value)
    if not 1 <= number <= maximum or str(number) != value:
        raise startup.StartupError(f'{setting} is outside its allowed range')
    return number


def _broker():
    bootstrap = startup.required('KAFKA_BOOTSTRAP_SERVERS')
    startup.required('CIRRUS_KAFKA_CA_FILE')
    return {'bootstrap.servers': bootstrap, **kafka_tls.client_settings()}


def _origin(setting, service):
    value = startup.required(setting)
    target = urlsplit(value)
    if (target.scheme != 'https' or not target.hostname or target.username is not None
            or target.password is not None or target.query or target.fragment
            or target.path.rstrip('/') != '/api/v1/' + service):
        raise startup.StartupError(f'{setting} must be the HTTPS service API base URL')
    return value


def attendance_config():
    """HTTP factory: real Keystone, private Swift, REST dependencies and photo dispatcher."""
    if 'CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE' in os.environ:
        raise startup.StartupError('finalizer credential setting is forbidden in Attendance HTTP')
    from confluent_kafka import Producer

    project = startup.required('CIRRUS_ATTENDANCE_PROJECT_ID')
    if not valid_id(project):
        raise startup.StartupError('invalid Attendance project ID')
    if startup.required('CIRRUS_SWIFT_PROJECT_ID') != project:
        raise startup.StartupError('Attendance and Swift project scopes must match')
    max_bytes = _number('CIRRUS_MAX_PHOTO_BYTES', 10485760)
    if max_bytes != 10485760:
        raise startup.StartupError('CIRRUS_MAX_PHOTO_BYTES must match the upload contract')
    retention = _number('CIRRUS_SWIFT_RETENTION_SECONDS', 2147483647)
    concurrency = _number('CIRRUS_UPLOAD_CONCURRENCY', 4)
    connect = _database('CIRRUS_DATABASE_DSN_FILE', 'attendance_api')
    validator = startup.keystone_validator(live_attendance_validator, 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE')
    if all(mapping.project_id != project for mapping in validator.module_map.values()):
        raise startup.StartupError('no configured Attendance module belongs to this project')
    startup.required('CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE')
    bearer = service_token_provider(project)
    ca = startup.required('CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE')
    if not os.path.isabs(ca):
        raise startup.StartupError('Attendance dependency CA must be an absolute path')
    dependencies = Dependencies(
        RestClient(_origin('CIRRUS_STUDENTS_BASE_URL', 'students'), bearer, cafile=ca),
        RestClient(_origin('CIRRUS_RECOGNITION_BASE_URL', 'recognition'), bearer, cafile=ca),
    )
    broker = _broker()
    container = startup.required('CIRRUS_SWIFT_CONTAINER')
    writer = SwiftObjectAdapter.from_credential_file(
        startup.required('CIRRUS_SWIFT_CREDENTIAL_FILE'), container=container,
        actor='attendance-uploader', max_photo_bytes=max_bytes,
        storage_url=startup.required('CIRRUS_SWIFT_STORAGE_URL'), project_id=project,
        cafile=startup.required('CIRRUS_SWIFT_CA_FILE'), allow_tempauth=False,
    )
    return {
        'connect': connect, 'validator': validator, 'project_id': project,
        'dependencies': dependencies,
        'upload_service': PhotoUploadService(connect=connect, writer=writer, project_id=project,
                                           container=container, max_photo_bytes=max_bytes,
                                           retention_seconds=retention),
        'photo_producer': Producer({**broker, 'acks': 'all', 'enable.idempotence': True,
                                    'message.timeout.ms': 10000}),
        'max_photo_bytes': max_bytes, 'max_concurrent_uploads': concurrency,
    }


def finalizer_config():
    """Separate finalizer: no HTTP, Keystone, Swift or attendance_api credential."""
    if any(name in os.environ for name in ('CIRRUS_DATABASE_DSN_FILE', 'CIRRUS_SWIFT_CREDENTIAL_FILE')) or any(
            name.startswith('CIRRUS_KEYSTONE_') and name.endswith('_CREDENTIAL_FILE') for name in os.environ):
        raise startup.StartupError('HTTP credential settings are forbidden in the Attendance finalizer')
    connect = _database('CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE', 'attendance_finalizer')
    return {'connect': connect, 'publisher': KafkaPublisher(_broker())}
