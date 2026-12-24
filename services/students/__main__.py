"""Students API entry point. Identities come from Keystone only; there is no synthetic mode."""
import os

from services import startup
from services.auth.http import valid_id
from services.auth.keystone import students_validator
from services.students.http import students_server
from services.students.store import postgres_connector

# host, dbname, user and password must come from the DSN itself, never from a libpq default
# (ambient PG* variables, .pgpass or pg_service.conf) that this process did not choose.
REQUIRED_DSN_FIELDS = ('host', 'dbname', 'user', 'password')
# service and servicefile name another source (pg_service.conf); passfile names .pgpass.
FORBIDDEN_DSN_KEYS = ('service', 'servicefile', 'passfile')


def refuse_pg_environment():
    for name in sorted(os.environ):
        if name.startswith('PG'):
            raise startup.StartupError(
                f'{name} must not be set: the database DSN comes only from CIRRUS_STUDENTS_DSN_FILE')


def database(dsn):
    from psycopg import ProgrammingError
    from psycopg.conninfo import conninfo_to_dict
    refuse_pg_environment()
    try:
        parsed = conninfo_to_dict(dsn)
    except ProgrammingError:  # Its text can quote the DSN.
        raise startup.StartupError('the file of CIRRUS_STUDENTS_DSN_FILE must hold a PostgreSQL DSN') from None
    for field in REQUIRED_DSN_FIELDS:
        if not parsed.get(field):
            raise startup.StartupError(f'the DSN of CIRRUS_STUDENTS_DSN_FILE must set {field}')
    for key in FORBIDDEN_DSN_KEYS:
        if key in parsed:
            raise startup.StartupError(f'the DSN of CIRRUS_STUDENTS_DSN_FILE must not set {key}')
    return postgres_connector(dsn)


def prepare():
    address = startup.bind_address('CIRRUS_STUDENTS_BIND_HOST', 'CIRRUS_STUDENTS_PORT')
    project = startup.required('CIRRUS_STUDENTS_PROJECT_ID')
    if not valid_id(project):
        raise startup.StartupError('CIRRUS_STUDENTS_PROJECT_ID is not a valid project ID')
    connect = database(startup.private_line('CIRRUS_STUDENTS_DSN_FILE'))
    # Required here: without the service map, Attendance could not read any roster.
    validator = startup.keystone_validator(students_validator, 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE')
    if all(mapping.project_id != project for mapping in validator.module_map.values()):
        raise startup.StartupError('no module of CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE belongs to '
                                   'CIRRUS_STUDENTS_PROJECT_ID')
    telemetry = startup.telemetry('students')
    return address, lambda bound: students_server(bound, connect, validator, project_id=project,
                                                  telemetry=telemetry)


if __name__ == '__main__':
    startup.run('Students', prepare)
