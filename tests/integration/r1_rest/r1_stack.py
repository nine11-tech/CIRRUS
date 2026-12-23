"""Start the R1 REST walkthrough stack, optionally run a command against it, then clean up.

Reuses the S02-19 SAIO rehearsal (#37, run 8656df775660) building blocks from the
checked-out tree: tests/integration/checkpoint1_postgres.py (pinned PostgreSQL +
database/migrate.py) and checkpoint1_swift.py (pinned Swift all-in-one, TLS, TempAuth).

    python -B tests/integration/r1_rest/r1_stack.py --ui-dist .local/dist-rest -- CMD...

CMD runs with R1_BASE_URL, R1_USERNAME, R1_PASSWORD, R1_PROJECT_ID and R1_BROKER_URL set. Synthetic
data only. Not S03 evidence and not a DevStack deployment: Keystone, Kafka delivery
and inference are simulated. --tree runs Attendance, and the migrations it adds, from another checkout.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from uuid import uuid4

HERE = Path(__file__).resolve().parent
MODULE = 'synthetic-module'
ATTENDANCE_RUNTIME = 'attendance/003_service_runtime.sql'
# The Students contract example roster, in official order.
ROSTER = [('SYN-003', 'Synthetic Student Gamma'), ('SYN-001', 'Synthetic Student Alpha'),
          ('SYN-006', 'Synthetic Student Zeta'), ('SYN-002', 'Synthetic Student Beta'),
          ('SYN-005', 'Synthetic Student Epsilon'), ('SYN-004', 'Synthetic Student Delta')]


# Only the stack owner migrates or inspects all schemas. Attendance marks its own
# photo outbox rows published after the stand-in broker acknowledges them. It only reads
# retention_jobs (the photo insert trigger does); the cleanup role owns that ledger (S03-07).
GRANTS = {
    'students_api': """
        GRANT USAGE ON SCHEMA students TO students_api;
        GRANT SELECT, INSERT ON students.students, students.modules, students.enrollments,
            students.roster_snapshots, students.roster_rows, students.mutation_receipts TO students_api;
        GRANT UPDATE(module_name) ON students.modules TO students_api;
        GRANT UPDATE(row_count) ON students.roster_snapshots TO students_api;
        GRANT UPDATE(state, updated_at) ON students.enrollments TO students_api;
        GRANT EXECUTE ON FUNCTION students.bind_verified_actor(students.identifier, students.identifier)
            TO students_api;
    """,
    'attendance_api': """
        GRANT USAGE ON SCHEMA attendance TO attendance_api;
        GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA attendance TO attendance_api;
        GRANT USAGE ON ALL SEQUENCES IN SCHEMA attendance TO attendance_api;
        REVOKE INSERT ON attendance.retention_jobs FROM attendance_api;
        REVOKE ALL ON attendance.retention_audit FROM attendance_api;
        REVOKE ALL ON SEQUENCE attendance.retention_audit_audit_id_seq FROM attendance_api;
        GRANT UPDATE(revision, current_result_id) ON attendance.sessions TO attendance_api;
        GRANT UPDATE(row_count) ON attendance.roster_snapshots TO attendance_api;
        GRANT UPDATE(state, stored_at) ON attendance.photo_upload_requests TO attendance_api;
        GRANT UPDATE(photo_id) ON attendance.selected_photos TO attendance_api;
        GRANT UPDATE(published_at) ON attendance.outbox TO attendance_api;
    """,
    'recognition_api': """
        GRANT USAGE ON SCHEMA recognition TO recognition_api;
        GRANT SELECT ON recognition.results TO recognition_api;
    """,
    'recognition_worker': """
        GRANT USAGE ON SCHEMA recognition TO recognition_worker;
        GRANT SELECT, INSERT ON recognition.results TO recognition_worker;
    """,
}


# What PostgreSQL itself says the Attendance login may do with the retention ledger, whatever
# grants led there: direct, column, PUBLIC or inherited. A role membership is listed too, because
# SET ROLE could use it even when it is not inherited.
ATTENDANCE_RETENTION_RIGHTS = ('retention_jobs SELECT',)
RETENTION_RIGHTS_SQL = """
    WITH ledger(name) AS (VALUES ('retention_jobs'), ('retention_audit')),
    held(item) AS (
        SELECT name || ' ' || privilege FROM ledger, unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE',
            'TRUNCATE', 'REFERENCES', 'TRIGGER']
            -- PostgreSQL 17 added MAINTAIN; earlier versions refuse the name.
            || CASE WHEN current_setting('server_version_num')::int >= 170000 THEN ARRAY['MAINTAIN'] END) AS privilege
        WHERE has_table_privilege('attendance_api', 'attendance.' || name, privilege)
        UNION
        SELECT name || ' ' || privilege FROM ledger,
            unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) AS privilege
        WHERE has_any_column_privilege('attendance_api', 'attendance.' || name, privilege)
        UNION
        SELECT 'retention_audit_audit_id_seq ' || privilege FROM unnest(ARRAY['USAGE', 'SELECT', 'UPDATE']) AS privilege
        WHERE has_sequence_privilege('attendance_api', 'attendance.retention_audit_audit_id_seq', privilege)
        UNION
        SELECT 'member of ' || roleid::regrole FROM pg_auth_members WHERE member = 'attendance_api'::regrole
    )
    SELECT item FROM held ORDER BY item;
"""


class MigrationSetupError(RuntimeError):
    """Names migration files only, so the runner may print it."""


class GrantSetupError(RuntimeError):
    """Names tables and privileges only, so the runner may print it."""


def check_retention_rights(query):
    """Fail unless the Attendance login can read retention_jobs and nothing else in the ledger."""
    held = tuple(query(RETENTION_RIGHTS_SQL).splitlines())
    if held != ATTENDANCE_RETENTION_RIGHTS:
        raise GrantSetupError(f'attendance_api retention rights are {list(held)}, '
                              f'expected {list(ATTENDANCE_RETENTION_RIGHTS)}')
    return list(held)


def load_migrate(checkout):
    """That checkout's own database/migrate.py; it reads the SQL files next to it."""
    spec = importlib.util.spec_from_file_location('r1_migrate', Path(checkout) / 'database/migrate.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migration_runner(root, tree):
    """The one runner that covers this checkout and the Attendance checkout.

    Without --tree they are the same checkout. With --tree either chain may be longer, but the
    shorter one must be the start of the longer one with identical files. Anything else would need SQL outside the runner's history, so it is an error.
    """
    ours, theirs = load_migrate(root), load_migrate(tree)
    longer, shorter = (theirs, ours) if len(theirs.MIGRATIONS) > len(ours.MIGRATIONS) else (ours, theirs)
    for position, name in enumerate(shorter.MIGRATIONS):
        if longer.MIGRATIONS[position] != name:
            raise MigrationSetupError(f'Migration chains diverge at {name}')
        if longer.file_sql(name)[1] != shorter.file_sql(name)[1]:
            raise MigrationSetupError(f'Migration differs between checkouts: {name}')
    if ATTENDANCE_RUNTIME not in longer.MIGRATIONS:
        raise MigrationSetupError(f'{ATTENDANCE_RUNTIME} is in neither checkout')
    return longer


def apply_migrations(runner, database, psql):
    """Apply the chain through the runner only, then prove each file ran exactly once."""
    runner.apply(database, psql=psql)
    applied = [(name, operation) for name, _checksum, operation in runner.history(database, psql)]
    if applied != [(name, 'apply') for name in runner.MIGRATIONS]:
        raise MigrationSetupError('Migration history does not list each migration exactly once')
    return [name for name, _operation in applied]


def connections(process, roles):
    if process in ('students', 'attendance'):
        return {'dsn': roles[process + '_api']}
    if process == 'worker':
        return {'worker_dsn': roles['recognition_worker']}
    return {}  # Recognition API reads its own private DSN file.


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_port(port, process, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f'process exited with {process.returncode} before listening on {port}')
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f'nothing listening on {port}')


def private_file(path, content):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(content)
    return str(path)


def api(origin, method, path, token, body=None, expect=(200, 201)):
    data = None if body is None else json.dumps(body).encode()
    headers = {'Authorization': f'Bearer {token}', 'X-Correlation-ID': uuid4().hex}
    if body is not None:
        headers |= {'Content-Type': 'application/json'}
    if method != 'GET':
        headers['Idempotency-Key'] = uuid4().hex
    request = urllib.request.Request(origin + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status, payload = response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        status, payload = error.code, json.loads(error.read() or b'null')
    if status not in expect:
        raise RuntimeError(f'Students seed {method} returned HTTP {status}')
    return payload


def seed_students(origin, admin):
    """Seed through the real Students API, as the administration import would."""
    api(origin, 'POST', '/modules', admin, {'module_id': MODULE, 'module_name': 'Synthetic Module'})
    for student_id, name in ROSTER:
        api(origin, 'POST', '/students', admin, {'student_id': student_id, 'student_name': name})
        api(origin, 'PUT', f'/modules/{MODULE}/enrollments/{student_id}', admin, {'state': 'enrolled'})
    return api(origin, 'POST', f'/modules/{MODULE}/rosters', admin, {
        'source_id': 'synthetic-administration', 'expected_roster_version': 0,
        'students': [{'student_id': s, 'student_name': n} for s, n in ROSTER]})


class Stack:
    def __init__(self):
        self.processes, self.containers, self.log_handles = {}, [], []

    def spawn(self, name, args, *, env, cwd, logs):
        handle = open(logs / f'{name}.log', 'wb')
        self.log_handles.append(handle)
        self.processes[name] = subprocess.Popen(args, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT)
        return self.processes[name]

    def close(self):
        report = {}
        for name, process in reversed(list(self.processes.items())):
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
            report[name] = 'stopped'
        for handle in self.log_handles:
            handle.close()
        for container in self.containers:
            subprocess.run(['docker', 'rm', '-f', container], capture_output=True, timeout=60)
            gone = subprocess.run(['docker', 'inspect', container], capture_output=True).returncode != 0
            report[container.rsplit('-', 1)[0]] = 'removed' if gone else 'LEFT RUNNING'
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tree', type=Path, default=HERE.parents[2],
                        help='run Attendance from another checkout (default: this checkout)')
    parser.add_argument('--ui-dist', required=True, type=Path, help='VITE_API_MODE=rest build output')
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--attendance-image',
                        help='run Attendance in this local image (Python 3.12 with services/attendance/requirements.lock)')
    parser.add_argument('--keep-logs', type=Path, help='copy service logs here before cleanup')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = HERE.parents[2]
    tree, command = args.tree.resolve(), [c for c in args.command if c != '--']
    sys.path[:0] = [str(root / 'tests/integration'), str(root / 'database'), str(root)]
    import checkpoint1_postgres as pg
    import checkpoint1_swift as swift

    run_dir = Path(tempfile.mkdtemp(prefix='cirrus-r1-rest-'))
    logs = run_dir / 'logs'
    logs.mkdir()
    stack, record = Stack(), {'kind': 'R1 REST walkthrough stack (local rehearsal, not evidence)',
                              'attendance_commit': subprocess.run(['git', '-C', str(tree), 'rev-parse', 'HEAD'],
                                                            capture_output=True, text=True).stdout.strip(),
                              'started_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    status = 1
    try:
        migrate = migration_runner(root, tree)
        project = uuid4().hex   # also the Swift account, as in the S02-19 rehearsal
        bearers = {name: secrets.token_urlsafe(32) for name in
                   ('teacher', 'admin', 'attendance-service', 'recognition-service')}
        ports = {name: free_port() for name in
                 ('postgres', 'swift', 'auth', 'students', 'attendance', 'recognition', 'attendance-tls', 'keystone', 'gateway',
                  'worker')}

        db_key = secrets.token_urlsafe(24)
        db_name = pg.container_name()
        stack.containers.append(db_name)
        address = pg.start(run_dir, db_name, ports['postgres'], db_key)
        if not pg.wait_ready(db_name):
            raise RuntimeError('PostgreSQL did not become ready')
        psql = pg.psql_wrapper(run_dir, db_name)
        record['database'] = {'image': pg.image(), 'migrations': apply_migrations(migrate, pg.DATABASE, psql)}

        roles = {}
        for role, grants in GRANTS.items():
            key = secrets.token_hex(24)
            migrate.run(pg.DATABASE, f"CREATE ROLE {role} LOGIN PASSWORD '{key}';" + grants, psql)
            roles[role] = pg.dsn(address, role, key)
        record['database']['attendance_retention_rights'] = check_retention_rights(
            lambda sql: migrate.run(pg.DATABASE, sql, psql))
        reader_dsn = roles['recognition_api']
        tls = run_dir / 'attendance-tls'
        tls.mkdir()
        ca, server = swift.make_tls(tls)

        swift_config = None
        identities = swift.make_identities(lambda: secrets.token_hex(16), project)
        swift_name = swift.container_name()
        stack.containers.append(swift_name)
        auth_url, ca_file = swift.start(run_dir, identities, ports['swift'], swift_name)
        admin = swift.SwiftClient(auth_url, identities['cleanup'], cafile=str(ca_file))
        container = 'synthetic-private'
        swift.ensure_container(admin, container, readers=[identities['uploader']['user'], identities['reader']['user']],
                               writers=[identities['uploader']['user']])
        swift_config = {
            'container': container, 'storage_url': f'{auth_url}/v1/AUTH_{project}', 'ca_file': str(ca_file),
            'reader_file': private_file(run_dir / 'reader.json', json.dumps(swift.credential(identities['reader'], auth_url))),
            'credential_file': private_file(run_dir / 'uploader.json',
                                            json.dumps(swift.credential(identities['uploader'], auth_url))),
        }
        record['storage'] = {'image': swift.image(), 'container': container, 'tls': True}

        def origin(port, service):
            return f'http://127.0.0.1:{port}/api/v1/{service}'

        keystone = {'origin': f'http://127.0.0.1:{ports["keystone"]}', 'username': 'synthetic-teacher'}
        keystone['password'] = secrets.token_urlsafe(18)
        config = {
            'tls_server': str(server),
            'project_id': project, 'module_id': MODULE, 'tokens': bearers,
            'swift': swift_config, 'ui_dist': str(args.ui_dist.resolve()),
            'origins': {'auth': origin(ports['auth'], 'auth'), 'students': origin(ports['students'], 'students'),
                        'attendance': origin(ports['attendance'], 'attendance'),
                        'recognition': origin(ports['recognition'], 'recognition')},
            'keystone': keystone,
            'broker': f'http://127.0.0.1:{ports["worker"]}',
        }
        env = {'PATH': os.environ['PATH'], 'HOME': str(run_dir), 'LANG': 'C.UTF-8',
               'CIRRUS_ENV': 'development', 'CIRRUS_DATA_MODE': 'synthetic',
               'PYTHONPATH': os.pathsep.join([str(root), str(HERE)])}
        services = {
            'auth': ['-m', 'r1_services', 'auth'], 'students': ['-m', 'r1_services', 'students'],
            'keystone-standin': ['-m', 'r1_services', 'keystone'],
            'attendance': ['-m', 'services.attendance', '--factory', 'r1_identity:attendance_config',
                           '--bind', '127.0.0.1'],
            'attendance-tls': ['-m', 'r1_services', 'attendance-tls'],
            'recognition': ['-m', 'services.recognition'],
            'worker': ['-m', 'r1_worker'],
            'gateway': ['-m', 'r1_services', 'gateway'],
        }
        for name, argv in services.items():
            port = ports.get('keystone' if name == 'keystone-standin' else name)
            process_env = env.copy()
            process_env['CIRRUS_R1_RUN_FILE'] = private_file(
                run_dir / f'{name}.json', json.dumps(config | connections(name, roles)))
            cwd = tree if name == 'attendance' else root
            if name == 'attendance':
                process_env['PYTHONPATH'] = os.pathsep.join([str(tree), str(HERE)])
            if name == 'recognition':
                process_env.update(
                    CIRRUS_RECOGNITION_PORT=str(port), CIRRUS_RECOGNITION_PROJECT_ID=project,
                    CIRRUS_RECOGNITION_AUTH_FACTORY='r1_identity:validator',
                    CIRRUS_RECOGNITION_DSN_FILE=private_file(run_dir / 'api.dsn', reader_dsn),
                    CIRRUS_ATTENDANCE_BASE_URL=f"https://127.0.0.1:{ports['attendance-tls']}/api/v1/attendance",
                    CIRRUS_ATTENDANCE_CA_FILE=str(ca),
                    CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE=private_file(
                        run_dir / 'attendance.token', bearers['recognition-service']))
            elif port:
                argv.extend(['--port', str(port)])
            python = [args.python]
            if name in ('attendance', 'worker') and args.attendance_image:
                # The lock's numpy/OpenCV wheels (photo decoding) exist only for CPython 3.12.
                container = f'cirrus-r1-{name}-{uuid4().hex[:8]}'
                stack.containers.append(container)
                python = ['docker', 'run', '--rm', '--name', container, '--network', 'host',
                          '--user', f'{os.getuid()}:{os.getgid()}', '--security-opt', 'no-new-privileges:true',
                          '-v', f'{cwd}:{cwd}:ro', '-v', f'{HERE}:{HERE}:ro', '-v', f'{run_dir}:{run_dir}:ro', '-w', str(cwd),
                          *[f'-e{key}' for key in process_env], args.attendance_image, 'python']
            process = stack.spawn(name, [*python, '-B', *argv], env=process_env, cwd=cwd, logs=logs)
            if port:
                wait_port(port, process, seconds=60)
        record['services'] = {name: 'real' for name in ('auth', 'students', 'recognition')}
        record['services'].update({
            'attendance': 'real, from ' + ('this checkout' if tree == root else 'a separate checkout'),
            'worker': 'real worker, STAND-IN inference',
            'photo.stored': 'Attendance dispatcher, STAND-IN producer and broker (local HTTP hand-off, no Kafka)',
            'keystone': 'STAND-IN /identity/v3, token validation and grants',
            'gateway': 'local harness including Attendance TLS proxy',
        })

        roster = seed_students(config['origins']['students'], bearers['admin'])
        record['seed'] = {'roster_version': roster['roster_version'],
                          'students': len(roster['students'])}
        base = f'http://127.0.0.1:{ports["gateway"]}'
        print(json.dumps({'ready': base}), flush=True)
        if command:
            child_env = os.environ | {'R1_BASE_URL': base, 'R1_USERNAME': keystone['username'], 'R1_PROJECT_ID': project,
                                      'R1_BROKER_URL': config['broker']}
            child_env['R1_PASSWORD'] = keystone['password']
            status = subprocess.run(command, env=child_env).returncode
            record['command_exit'] = status
        else:
            print('Stack ready; press Ctrl+C to stop.', flush=True)
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                status = 0
        counts = subprocess.run([psql, '-X', '-qAt', '--dbname', pg.DATABASE, '-c',
                                 "SELECT json_build_object("
                                 "'sessions', (SELECT count(*) FROM attendance.sessions),"
                                 "'photo_objects', (SELECT count(*) FROM attendance.photo_objects),"
                                 "'photo_outbox_unpublished', (SELECT count(*) FROM attendance.outbox WHERE published_at IS NULL),"
                                 "'recognition_results', (SELECT count(*) FROM recognition.results),"
                                 "'finalizations', (SELECT count(*) FROM attendance.finalizations),"
                                 "'finalization_outbox', (SELECT count(*) FROM attendance.finalization_outbox),"
                                 "'audit_rows', (SELECT count(*) FROM attendance.audit_log))"],
                                capture_output=True, text=True, timeout=30)
        counts.check_returncode()
        after = record['database']['after'] = json.loads(counts.stdout)
        if after['recognition_results'] != after['photo_objects']:
            raise RuntimeError('Recognition row count does not match stored photos')
        if after['photo_outbox_unpublished']:
            raise RuntimeError('The photo dispatcher left photo.stored rows unpublished')
    except Exception as error:
        record['error'] = type(error).__name__
        if isinstance(error, (MigrationSetupError, GrantSetupError)):
            record['error_detail'] = str(error)
    finally:
        for name, process in stack.processes.items():
            if process.poll() is not None:
                status = 1
                record.setdefault('exited_early', {})[name] = process.returncode
        if args.keep_logs:
            args.keep_logs.mkdir(parents=True, exist_ok=True)
            for log in logs.glob('*.log'):
                shutil.copy(log, args.keep_logs / log.name)
        record['cleanup'] = stack.close()
        shutil.rmtree(run_dir, ignore_errors=True)
        record['cleanup']['run_dir'] = 'removed' if not run_dir.exists() else 'LEFT'
        record['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        print(json.dumps(record, indent=1), flush=True)
    sys.exit(status if 'error' not in record else 1)


if __name__ == '__main__':
    main()
