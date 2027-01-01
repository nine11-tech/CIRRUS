#!/usr/bin/env python3
"""Throwaway pinned PostgreSQL for the S02-19 rehearsal with the real attendance uploader.

The runner (root) starts the image pinned in infrastructure/versions.toml on a loopback port,
applies the repository's migrations with database/migrate.py, creates two login roles and seeds
one synthetic session for the run's binding:

- the uploader role may only read the session/roster rows and write the upload, object
  reference and outbox rows (what services/attendance needs);
- the reference role may only read attendance.photo_objects (the runner's reference probe).

The superuser password reaches Docker through a root-only --env-file, never a command line;
role passwords go to psql on stdin. The container is removed at cleanup.

`references SESSION_ID` (run by the reference probe under its own UID) prints that session's
photo_objects rows as JSON, using the DSN file named by CIRRUS_DATABASE_DSN_FILE.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tomllib
import uuid

ROOT = Path(__file__).resolve().parents[2]
DATABASE = 'cirrus'
UPLOADER_ROLE, REFERENCE_ROLE = 's0219_uploader', 's0219_reference'
SAFE_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
READY_SECONDS = 60
_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_KEY_SHAPE = re.compile(r'^[A-Za-z0-9_-]{16,128}$')

# Least privilege for services/attendance (store.py, outbox.py, http.py /healthz).
# FOR UPDATE on sessions needs an UPDATE grant; only the columns the upload changes are granted.
GRANTS = f"""
REVOKE ALL ON DATABASE {DATABASE} FROM PUBLIC;
GRANT CONNECT ON DATABASE {DATABASE} TO {UPLOADER_ROLE}, {REFERENCE_ROLE};
GRANT USAGE ON SCHEMA attendance TO {UPLOADER_ROLE}, {REFERENCE_ROLE};
GRANT SELECT ON attendance.sessions, attendance.roster_snapshots, attendance.finalizations
    TO {UPLOADER_ROLE};
GRANT UPDATE (revision, current_result_id) ON attendance.sessions TO {UPLOADER_ROLE};
GRANT SELECT, INSERT ON attendance.photo_upload_requests, attendance.outbox TO {UPLOADER_ROLE};
-- Only the columns the upload and the outbox change: never the digest, ETag, object or binding.
GRANT UPDATE (state, stored_at) ON attendance.photo_upload_requests TO {UPLOADER_ROLE};
GRANT UPDATE (published_at) ON attendance.outbox TO {UPLOADER_ROLE};
GRANT INSERT ON attendance.photo_objects TO {UPLOADER_ROLE};
GRANT SELECT ON attendance.photo_objects TO {REFERENCE_ROLE};
"""


def image():
    manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return manifest['images']['postgres']['target']


def container_name():
    return f'cirrus-s0219-pg-{uuid.uuid4().hex[:12]}'


def literal(value):
    if not isinstance(value, str) or '\x00' in value:
        raise ValueError('invalid SQL literal')
    return "'" + value.replace("'", "''") + "'"


def _docker():
    found = shutil.which('docker', path=SAFE_PATH)
    if not found:
        raise RuntimeError('docker is not installed')
    return found


def _login_key(value):
    if not isinstance(value, str) or not _KEY_SHAPE.fullmatch(value):
        raise ValueError('database passwords must be 16-128 URL-safe characters')
    return value


def start(run_dir, name, port, superuser_key):
    """Start the pinned image on 127.0.0.1:port. The password goes in a root-only env file,
    deleted as soon as `docker run` returns (Docker has read it by then), success or not."""
    content = f'POSTGRES_PASSWORD={_login_key(superuser_key)}\nPOSTGRES_DB={DATABASE}\n'
    env_file = Path(run_dir) / 'postgres.env'
    fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as handle:
        handle.write(content)
    try:
        subprocess.run([_docker(), 'run', '-d', '--rm', '--name', name, '--memory', '1g',
                        '--security-opt', 'no-new-privileges:true', '--env-file', str(env_file),
                        '-p', f'127.0.0.1:{int(port)}:5432', image()],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300)
    finally:
        env_file.unlink(missing_ok=True)
    return f'127.0.0.1:{int(port)}'


def wait_ready(name, deadline_seconds=READY_SECONDS):
    """Ready on TCP, which the image's entrypoint only opens after initialization."""
    deadline = time.monotonic() + deadline_seconds
    while time.monotonic() < deadline:
        result = subprocess.run([_docker(), 'exec', name, 'pg_isready', '-q', '-h', '127.0.0.1',
                                 '-U', 'postgres', '-d', DATABASE],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        if result.returncode == 0:
            return True
        time.sleep(1)
    return False


def psql_wrapper(run_dir, name):
    """database/migrate.py calls `psql ARGS`; this runs it inside the container as postgres
    over the local socket. Root-only, in the runner's own folder."""
    path = Path(run_dir) / 'psql'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700)
    with os.fdopen(fd, 'w') as handle:
        handle.write(f'#!/bin/sh\nexec {_docker()} exec -i {name} psql -U postgres "$@"\n')
    return str(path)


# The SAIO rehearsal's teacher (checkpoint1_identity.SUBJECT). Attendance lets a teacher upload only
# to a session they created, so the seeded session belongs to the teacher who will upload.
TEACHER = 's0219-synthetic-teacher'


def seed_sql(binding, *, uploader_key, reference_key, teacher=TEACHER):
    if not isinstance(teacher, str) or not _ID.fullmatch(teacher):
        raise ValueError('the teacher subject is not a contract Id')
    for field in ('session_id', 'module_id', 'snapshot_id'):
        if not _ID.fullmatch(binding[field]):
            raise ValueError(f'binding {field} is not a contract Id')
    if type(binding['roster_version']) is not int or binding['roster_version'] < 1:
        raise ValueError('binding roster_version must be a positive integer')
    session, module, snapshot = (literal(binding[f]) for f in ('session_id', 'module_id', 'snapshot_id'))
    return (
        f"CREATE ROLE {UPLOADER_ROLE} LOGIN PASSWORD {literal(_login_key(uploader_key))};\n"
        f"CREATE ROLE {REFERENCE_ROLE} LOGIN PASSWORD {literal(_login_key(reference_key))};\n"
        + GRANTS +
        "INSERT INTO attendance.roster_snapshots (snapshot_id, module_id, roster_version, source_id, "
        "captured_at, copied_by, correlation_id, row_count) VALUES "
        f"({snapshot}, {module}, {binding['roster_version']}, 's0219-roster-source', clock_timestamp(), "
        f"'s0219-runner', 's0219-seed', 1);\n"
        "INSERT INTO attendance.roster_rows (snapshot_id, student_id, roster_position, student_name) "
        f"VALUES ({snapshot}, 's0219-student', 1, 'Synthetic Student');\n"
        "INSERT INTO attendance.sessions (session_id, snapshot_id, created_by, correlation_id) "
        f"VALUES ({session}, {snapshot}, {literal(teacher)}, 's0219-seed');\n"
    )


def prepare(psql, binding, *, uploader_key, reference_key, teacher=TEACHER):
    """Migrations (the repository's runner and order), then roles, grants and the seed, in one
    transaction. Returns the applied migration names."""
    sys.path.insert(0, str(ROOT / 'database'))
    try:
        import migrate
    finally:
        sys.path.pop(0)
    migrate.apply(DATABASE, psql=psql)
    result = subprocess.run([psql, '-X', '-qAt', '-1', '-v', 'ON_ERROR_STOP=1', '--dbname', DATABASE],
                            input=seed_sql(binding, uploader_key=uploader_key,
                                           reference_key=reference_key, teacher=teacher),
                            text=True, capture_output=True, timeout=60)
    if result.returncode:
        # psql echoes no statement text with -q; the error names the object, not the password.
        raise RuntimeError(f'database seed failed: {result.stderr.strip()[:500]}')
    return list(migrate.MIGRATIONS)


def dsn(address, role, password):
    host, port = address.rsplit(':', 1)
    return (f'host={host} port={int(port)} dbname={DATABASE} user={role} '
            f'password={_login_key(password)} sslmode=disable connect_timeout=5')


def references(session_id):
    """The session's object-reference rows, as the runner's check_references expects."""
    import psycopg
    from psycopg.rows import dict_row
    if not _ID.fullmatch(session_id):
        raise SystemExit('invalid session id')
    target = Path(os.environ['CIRRUS_DATABASE_DSN_FILE']).read_text(encoding='utf-8').strip()
    with psycopg.connect(target, row_factory=dict_row) as db:
        rows = db.execute(
            'SELECT photo_id, session_id, container, object_id, etag, stored_by, correlation_id, '
            'stored_at FROM attendance.photo_objects WHERE session_id = %s ORDER BY photo_id',
            (session_id,)).fetchall()
    print(json.dumps([{**row, 'stored_at': row['stored_at'].isoformat()} for row in rows]))


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'references':
        raise SystemExit('usage: checkpoint1_postgres.py references SESSION_ID')
    references(sys.argv[2])
