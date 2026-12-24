"""Students API entry point. Identities come from Keystone only; there is no synthetic mode."""
from services import startup
from services.auth.http import valid_id
from services.auth.keystone import students_validator
from services.students.http import students_server
from services.students.store import postgres_connector


def database(dsn):
    from psycopg import ProgrammingError
    from psycopg.conninfo import conninfo_to_dict
    try:
        conninfo_to_dict(dsn)
    except ProgrammingError:  # Its text can quote the DSN.
        raise startup.StartupError('the file of CIRRUS_STUDENTS_DSN_FILE must hold a PostgreSQL DSN') from None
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
