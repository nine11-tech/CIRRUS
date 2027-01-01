"""Recognition read API entry point. Credentials are protected local files."""
import os
import re
import stat

from services.auth.service_token import service_token_provider
from services.recognition.api import recognition_server
from services.recognition.bindings import AttendanceBindings
from services.recognition.consumer import load_factory
from services.recognition.read_store import PostgresResults


def private_text(path, limit=16384):
    if not isinstance(path, str) or not os.path.isabs(path) or path != os.path.normpath(path):
        raise ValueError('Protected absolute credential path required')
    directory = os.open('/', os.O_PATH | os.O_DIRECTORY)
    try:
        parts = path.split('/')[1:]
        for part in parts[:-1]:
            child = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                    or info.st_nlink != 1 or info.st_size > limit):
                raise ValueError('Unsafe credential file')
            with os.fdopen(fd, closefd=False) as stream:
                value = stream.read(limit + 1).strip()
            if not value or len(value) > limit or '\n' in value or '\r' in value:
                raise ValueError('Invalid credential file')
            return value
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def results_store():
    import psycopg
    dsn = private_text(os.environ.get('CIRRUS_RECOGNITION_DSN_FILE'))
    return PostgresResults(lambda: psycopg.connect(dsn, connect_timeout=5))


def attendance_bearer(project_id):
    """The bearer source for Attendance reads: a renewable token, or a fixed file in tests."""
    bearer_path = os.environ.get('CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE')
    if (bearer_path is None) == (os.environ.get('CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE') is None):
        raise ValueError('Exactly one of CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE and the test-only '
                         'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE is required')
    if bearer_path is None:
        return service_token_provider(project_id)

    def token():
        value = private_text(bearer_path)
        if not re.fullmatch(r'[A-Za-z0-9._~+/=\-]{1,8192}', value, flags=re.ASCII):
            raise ValueError('Invalid Attendance service bearer')
        return value

    return token


def main():
    bearer = attendance_bearer(os.environ['CIRRUS_RECOGNITION_PROJECT_ID'])
    bindings = AttendanceBindings(os.environ['CIRRUS_ATTENDANCE_BASE_URL'],
                                  cafile=os.environ['CIRRUS_ATTENDANCE_CA_FILE'], bearer_source=bearer)
    validator = load_factory(os.environ['CIRRUS_RECOGNITION_AUTH_FACTORY'])()
    server = recognition_server((os.environ.get('CIRRUS_RECOGNITION_BIND_HOST', '127.0.0.1'),
                                 int(os.environ.get('CIRRUS_RECOGNITION_PORT', '8003'))), token_validator=validator,
                                repository=results_store(), bindings=bindings,
                                project_id=os.environ['CIRRUS_RECOGNITION_PROJECT_ID'])
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
