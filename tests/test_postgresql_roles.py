"""database/roles.py against an isolated PostgreSQL cluster with SCRAM logins over TCP.

The cluster is this test's own: initdb in a private folder, the bootstrap user on a private
Unix socket (trust), and service roles on 127.0.0.1 with scram-sha-256 only, so a login here
proves the verifier roles.py computed.
"""
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402

DATABASE = 'cirrus'
KEYS = {'attendance_api': 'attendance-key-0123456789',
        'recognition_worker': 'worker-key-0123456789abc',
        'recognition_api': 'reader-key-0123456789abc',
        'notifications_worker': 'notify-key-0123456789abc',
        'students_api': 'students-key-0123456789ab',
        'attendance_finalizer': 'finalizer-key-0123456789'}


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class DatabaseRolesPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.geteuid() == 0:
            raise unittest.SkipTest('BLOCKED: run as a non-root user')
        config = shutil.which('pg_config')
        bindir = Path(subprocess.check_output([config, '--bindir'], text=True).strip()) if config else None
        cls.bins = {name: str(bindir / name) if bindir and (bindir / name).is_file() else shutil.which(name)
                    for name in ('initdb', 'pg_ctl', 'psql')}
        if not all(cls.bins.values()):
            raise unittest.SkipTest('BLOCKED: PostgreSQL tools missing')
        cls.path = Path(tempfile.mkdtemp(prefix='cirrus-roles-'))
        cls.addClassCleanup(cls.stop)
        cls.data, cls.sock, cls.log = cls.path / 'data', cls.path / 'socket', cls.path / 'server.log'
        cls.sock.mkdir(mode=0o700)
        cls.port = str(free_port())
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
        cls.env.update(PGHOST=str(cls.sock), PGPORT=cls.port, PGUSER='cirrus_boot', PGDATABASE=DATABASE,
                       PGCONNECT_TIMEOUT='5', PGPASSFILE=str(cls.path / 'unused-passfile'))
        cls.run_bin('initdb', '-D', str(cls.data), '--username=cirrus_boot', '--auth-local=trust',
                    '--auth-host=scram-sha-256', '--encoding=UTF8', '--no-locale')
        # Every statement is logged, so the test can show no password reaches the server in clear.
        options = ['-F', '-h', '127.0.0.1', '-k', str(cls.sock), '-p', cls.port,
                   '-c', 'log_statement=all', '-c', 'password_encryption=scram-sha-256']
        cls.run_bin('pg_ctl', '-D', str(cls.data), '-l', str(cls.log), '-o', shlex.join(options),
                    '-w', '-t', '20', 'start')
        cls.run_bin('psql', '-X', '-q', '-d', 'postgres', '-c', f'CREATE DATABASE {DATABASE};')
        migrate = subprocess.run([sys.executable, '-B', str(ROOT / 'database/migrate.py'), 'apply',
                                  '--database', DATABASE], env=cls.env, text=True, capture_output=True,
                                 timeout=120)
        if migrate.returncode:
            raise RuntimeError(migrate.stderr)

    @classmethod
    def stop(cls):
        if (cls.data / 'postmaster.pid').exists():
            cls.run_bin('pg_ctl', '-D', str(cls.data), '-m', 'immediate', '-w', '-t', '20', 'stop')
        if not (cls.data / 'postmaster.pid').exists():
            shutil.rmtree(cls.path)

    @classmethod
    def run_bin(cls, name, *args, input=None, env=None):
        return subprocess.run([cls.bins[name], *args], env=env or cls.env, input=input, text=True,
                              capture_output=True, check=True, timeout=60).stdout

    def sql(self, statement):
        return self.run_bin('psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', input=statement).strip()

    def dsn_files(self, keys=None, users=None, mode=0o400, uri=False):
        folder = Path(tempfile.mkdtemp(dir=self.path))
        files = {}
        for role, key in (keys or KEYS).items():
            user = (users or {}).get(role, role)
            login = f'{user}:{key}'  # a libpq URI, assembled so no literal credential URL is here
            text = ('postgresql://' + login + f'@127.0.0.1:{self.port}/{DATABASE}' if uri else
                    f"host=127.0.0.1 port={self.port} dbname={DATABASE} user={user} password='{key}'")
            path = folder / role
            path.write_text(text + '\n', encoding='utf-8')
            path.chmod(mode)
            files[role] = str(path)
        return files

    def apply(self, files, folder=roles.ROLES):
        env = dict(self.env)
        old = os.environ.copy()
        os.environ.clear()
        os.environ.update(env)
        try:
            return roles.apply(DATABASE, files, psql=self.bins['psql'], folder=folder)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def login(self, role, key, statement):
        """Run one statement as `role` over TCP with SCRAM. (exit status, output)."""
        env = {k: v for k, v in self.env.items() if not k.startswith('PG')}
        env.update(PGHOST='127.0.0.1', PGPORT=self.port, PGUSER=role, PGDATABASE=DATABASE, PGPASSWORD=key,
                   PGCONNECT_TIMEOUT='5', PGPASSFILE=str(self.path / 'unused-passfile'))
        result = subprocess.run([self.bins['psql'], '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-c', statement],
                                env=env, text=True, capture_output=True, timeout=30)
        return result.returncode, (result.stdout + result.stderr).strip()

    def privileges(self, role):
        rows = self.sql(f"""
            SELECT table_schema || '.' || table_name || ':' || privilege_type
              FROM information_schema.role_table_grants WHERE grantee = '{role}'
            UNION ALL
            SELECT table_schema || '.' || table_name || '.' || column_name || ':' || privilege_type
              FROM information_schema.column_privileges WHERE grantee = '{role}'
               AND NOT EXISTS (SELECT 1 FROM information_schema.role_table_grants t
                                WHERE t.grantee = '{role}' AND t.table_schema = column_privileges.table_schema
                                  AND t.table_name = column_privileges.table_name
                                  AND t.privilege_type = column_privileges.privilege_type)
            UNION ALL
            SELECT routine_schema || '.' || routine_name || '():' || privilege_type
              FROM information_schema.routine_privileges WHERE grantee = '{role}'
            ORDER BY 1;""")
        return set(rows.splitlines())

    # --- tests ----------------------------------------------------------------------------

    def test_roles_log_in_with_scram_and_hold_exactly_their_grants(self):
        self.assertEqual(self.apply(self.dsn_files()), sorted(KEYS))
        for role, key in KEYS.items():
            with self.subTest(role=role):
                status, output = self.login(role, key, 'SELECT current_user;')
                self.assertEqual((status, output), (0, role))
                stored = self.sql(f"SELECT rolpassword FROM pg_authid WHERE rolname = '{role}';")
                self.assertTrue(stored.startswith('SCRAM-SHA-256$4096:'))
                attrs = self.sql(f"SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, "
                                 f"rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = '{role}';")
                self.assertEqual(attrs, 'f|f|f|f|f|f|t')
        self.assertEqual(self.privileges('recognition_api'), {'recognition.results:SELECT'})
        self.assertEqual(self.privileges('recognition_worker'),
                         {'recognition.results:SELECT', 'recognition.results:INSERT'})
        attendance = self.privileges('attendance_api')
        self.assertIn('attendance.sessions.revision:UPDATE', attendance)
        self.assertIn('attendance.photo_upload_requests.state:UPDATE', attendance)
        self.assertNotIn('attendance.photo_upload_requests.request_digest:UPDATE', attendance)
        self.assertNotIn('attendance.photo_upload_requests:UPDATE', attendance)
        self.assertFalse({p for p in attendance if not p.startswith('attendance.')})
        tables = ('receipts', 'requests', 'inbox', 'outbox', 'dead_letters')
        self.assertEqual(self.privileges('notifications_worker'),
                         {f'notifications.{t}:{p}' for t in tables for p in ('SELECT', 'INSERT')}
                         | {'notifications.quarantine:INSERT', 'notifications.requests.status:UPDATE',
                            'notifications.outbox.published_at:UPDATE', 'notifications.dead_letters.sent_at:UPDATE'})
        tables = ('students', 'modules', 'enrollments', 'roster_snapshots', 'roster_rows', 'mutation_receipts')
        self.assertEqual(self.privileges('students_api'),
                         {f'students.{t}:{p}' for t in tables for p in ('SELECT', 'INSERT')}
                         | {'students.bind_verified_actor():EXECUTE', 'students.enrollments.state:UPDATE',
                            'students.enrollments.updated_at:UPDATE', 'students.modules.created_at:UPDATE',
                            'students.roster_snapshots.row_count:UPDATE'})
        self.assertEqual(self.privileges('attendance_finalizer'),
                         {f'attendance.{t}:SELECT' for t in ('finalization_outbox', 'finalizations', 'sessions',
                                                            'roster_snapshots')}
                         | {f'attendance.finalization_outbox.{c}:UPDATE' for c in ('attempts', 'available_at',
                                                                                    'delivered_at')})
        # The migration revoked bind_verified_actor from PUBLIC: only students_api may call it.
        function = "'students.bind_verified_actor(students.identifier, students.identifier)'"
        for role in KEYS:
            with self.subTest(execute=role):
                self.assertEqual(self.sql(f"SELECT has_function_privilege('{role}', {function}, 'EXECUTE');"),
                                 't' if role == 'students_api' else 'f')

    def test_what_each_role_may_and_may_not_do(self):
        self.apply(self.dsn_files())
        allowed = [('attendance_api', 'SELECT count(*) FROM attendance.sessions;'),
                   ('recognition_api', 'SELECT count(*) FROM recognition.results;'),
                   ('recognition_worker', 'SELECT count(*) FROM recognition.results;'),
                   ('notifications_worker', 'SELECT count(*) FROM notifications.inbox;'),
                   ('students_api', 'SELECT count(*) FROM students.enrollments;'),
                   ('attendance_finalizer', 'SELECT count(*) FROM attendance.finalization_outbox;')]
        denied = [('recognition_api', 'DELETE FROM recognition.results;'),
                  ('recognition_api', 'SELECT count(*) FROM attendance.sessions;'),
                  ('recognition_worker', 'UPDATE recognition.results SET result_id = result_id;'),
                  ('recognition_worker', 'DELETE FROM recognition.results;'),
                  ('attendance_api', 'SELECT count(*) FROM recognition.results;'),
                  ('attendance_api', 'SELECT count(*) FROM students.students;'),
                  ('attendance_api', "UPDATE attendance.photo_upload_requests SET request_digest = request_digest;"),
                  ('attendance_api', 'DELETE FROM attendance.outbox;'),
                  ('attendance_api', 'CREATE TABLE public.x (i int);'),
                  ('notifications_worker', 'SELECT count(*) FROM notifications.quarantine;'),
                  ('notifications_worker', 'DELETE FROM notifications.inbox;'),
                  ('notifications_worker', 'UPDATE notifications.requests SET recipient_id = recipient_id;'),
                  ('notifications_worker', 'CREATE TABLE notifications.x (i int);'),
                  ('notifications_worker', 'SELECT count(*) FROM attendance.finalizations;'),
                  ('attendance_api', 'SELECT count(*) FROM notifications.inbox;'),
                  ('students_api', 'UPDATE students.modules SET module_name = module_name;'),
                  ('students_api', 'UPDATE students.enrollments SET module_id = module_id;'),
                  ('students_api', 'SELECT count(*) FROM students.sensitive_audit;'),
                  ('students_api', "INSERT INTO students.sensitive_audit (actor_id) VALUES ('x');"),
                  ('students_api', 'SELECT count(*) FROM students.audit_context;'),
                  ('students_api', 'SELECT count(*) FROM students.reference_objects;'),
                  ('students_api', 'SELECT count(*) FROM students.retention_jobs;'),
                  ('students_api', 'DELETE FROM students.enrollments;'),
                  ('students_api', 'SELECT count(*) FROM attendance.sessions;'),
                  ('attendance_finalizer', "INSERT INTO attendance.finalization_outbox (event_id, session_id) "
                                           "VALUES ('x', 'y');"),
                  ('attendance_finalizer', 'UPDATE attendance.finalization_outbox SET event_id = event_id;'),
                  ('attendance_finalizer', 'DELETE FROM attendance.finalization_outbox;'),
                  ('attendance_finalizer', 'SELECT count(*) FROM attendance.reviews;'),
                  ('attendance_finalizer', 'SELECT count(*) FROM students.students;')]
        for role, statement in allowed:
            with self.subTest(allowed=statement, role=role):
                self.assertEqual(self.login(role, KEYS[role], statement), (0, '0'))
        for role, statement in denied:
            with self.subTest(denied=statement, role=role):
                status, output = self.login(role, KEYS[role], statement)
                self.assertNotEqual(status, 0)
                self.assertIn('permission denied', output)

    def test_rerun_rotates_passwords_and_revokes_what_is_not_granted(self):
        self.apply(self.dsn_files())
        # A privilege added by hand, outside the catalogue, is gone after the next run.
        self.sql('GRANT DELETE ON recognition.results TO recognition_api; '
                 'GRANT CREATE ON SCHEMA recognition TO recognition_api;')
        rotated = dict(KEYS, recognition_api='rotated-key-0123456789ab')
        self.apply(self.dsn_files(rotated, uri=True))
        self.assertEqual(self.privileges('recognition_api'), {'recognition.results:SELECT'})
        self.assertEqual(self.sql("SELECT has_schema_privilege('recognition_api', 'recognition', 'CREATE');"), 'f')
        self.assertNotEqual(self.login('recognition_api', KEYS['recognition_api'], 'SELECT 1;')[0], 0)
        self.assertEqual(self.login('recognition_api', rotated['recognition_api'], 'SELECT 1;'), (0, '1'))
        self.apply(self.dsn_files())  # restore for the other tests

    def test_a_grant_removed_from_the_catalogue_is_revoked(self):
        folder = Path(tempfile.mkdtemp(dir=self.path))
        for path in roles.ROLES.glob('*.sql'):
            text = path.read_text(encoding='utf-8')
            if path.stem == 'recognition_worker':
                text = text.replace('SELECT, INSERT', 'SELECT')
            (folder / path.name).write_text(text, encoding='utf-8')
        self.apply(self.dsn_files(), folder=folder)
        self.assertEqual(self.privileges('recognition_worker'), {'recognition.results:SELECT'})
        self.apply(self.dsn_files())
        self.assertIn('recognition.results:INSERT', self.privileges('recognition_worker'))

    def test_a_function_grant_removed_from_the_catalogue_is_revoked(self):
        # apply revokes ALL ON ALL FUNCTIONS IN SCHEMA before granting, so EXECUTE does not survive.
        function = "'students.bind_verified_actor(students.identifier, students.identifier)'"
        check = f"SELECT has_function_privilege('students_api', {function}, 'EXECUTE');"
        self.apply(self.dsn_files())
        self.assertEqual(self.sql(check), 't')
        folder = Path(tempfile.mkdtemp(dir=self.path))
        for path in roles.ROLES.glob('*.sql'):
            text = path.read_text(encoding='utf-8')
            if path.stem == 'students_api':
                start = text.index('GRANT EXECUTE')
                text = text[:start] + text[text.index(';', start) + 1:]
            (folder / path.name).write_text(text, encoding='utf-8')
        self.apply(self.dsn_files(), folder=folder)
        self.assertEqual(self.sql(check), 'f')
        self.assertNotIn('students.bind_verified_actor():EXECUTE', self.privileges('students_api'))
        self.apply(self.dsn_files())
        self.assertEqual(self.sql(check), 't')

    def test_memberships_are_revoked_both_ways_so_set_role_is_denied(self):
        self.apply(self.dsn_files())
        hanger_key = 'hanger-on-key-0123456789'
        self.addCleanup(self.sql, 'DROP OWNED BY wide_reader; DROP ROLE IF EXISTS hanger_on, wide_reader, delegate;')
        self.sql(f"""
            CREATE ROLE wide_reader NOLOGIN;
            CREATE ROLE delegate NOLOGIN;
            CREATE ROLE hanger_on LOGIN PASSWORD '{hanger_key}';
            GRANT USAGE ON SCHEMA students TO wide_reader;
            GRANT SELECT ON students.students TO wide_reader;
            GRANT wide_reader TO delegate WITH ADMIN OPTION;
            -- The service logins become members of other roles, one of them by two grantors...
            GRANT wide_reader TO recognition_api;
            GRANT pg_read_all_data TO recognition_api WITH SET TRUE;
            GRANT wide_reader TO attendance_api;
            GRANT wide_reader TO attendance_api GRANTED BY delegate;
            -- ...and another login becomes a member of a service login.
            GRANT recognition_worker TO hanger_on;""")
        read = 'SET ROLE wide_reader; SELECT count(*) >= 0 FROM students.students;'
        # Before the rerun, each path works: NOINHERIT does not stop SET ROLE.
        self.assertEqual(self.login('recognition_api', KEYS['recognition_api'], read), (0, 't'))
        self.assertEqual(self.login('attendance_api', KEYS['attendance_api'], read), (0, 't'))
        self.assertEqual(self.login('recognition_api', KEYS['recognition_api'],
                                    'SET ROLE pg_read_all_data; SELECT count(*) >= 0 FROM students.students;'),
                         (0, 't'))
        self.assertEqual(self.login('hanger_on', hanger_key, 'SELECT count(*) FROM recognition.results;'), (0, '0'))

        self.apply(self.dsn_files())
        catalogue = "('attendance_api', 'attendance_finalizer', 'notifications_worker', 'recognition_api', 'recognition_worker', 'students_api')"
        self.assertEqual(self.sql(f"""
            SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
              JOIN pg_roles r ON r.oid = m.member
             WHERE g.rolname IN {catalogue} OR r.rolname IN {catalogue};"""), '0')
        for role, target in (('recognition_api', 'wide_reader'), ('recognition_api', 'pg_read_all_data'),
                             ('attendance_api', 'wide_reader')):
            with self.subTest(role=role, target=target):
                status, output = self.login(role, KEYS[role], f'SET ROLE {target}; SELECT 1;')
                self.assertNotEqual(status, 0)
                self.assertIn(f'permission denied to set role "{target}"', output)
        status, output = self.login('hanger_on', hanger_key, 'SELECT count(*) FROM recognition.results;')
        self.assertNotEqual(status, 0)
        self.assertIn('permission denied for database', output)
        # Roles outside the catalogue keep their own memberships and attributes.
        self.assertEqual(self.sql("SELECT pg_has_role('delegate', 'wide_reader', 'USAGE WITH ADMIN OPTION');"), 't')
        self.assertEqual(self.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'hanger_on';"), 't')

    def test_a_membership_that_cannot_be_revoked_fails_the_run(self):
        # A membership the service login granted itself (through an admin option it should never
        # have held) depends on that option: the run stops and changes nothing, it does not cascade.
        self.apply(self.dsn_files())
        self.addCleanup(self.sql, 'DROP ROLE IF EXISTS side_role, side_member;')
        self.sql("""
            CREATE ROLE side_role NOLOGIN;
            CREATE ROLE side_member NOLOGIN;
            GRANT side_role TO recognition_api WITH ADMIN OPTION;
            GRANT side_role TO side_member GRANTED BY recognition_api;""")
        before = self.sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'recognition_api';")
        with self.assertRaises(roles.RoleError) as caught:
            self.apply(self.dsn_files(dict(KEYS, recognition_api='rotated-key-0123456789ab')))
        self.assertIn('dependent privileges exist', str(caught.exception))
        self.assertEqual(self.sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'recognition_api';"), before)
        self.assertEqual(self.sql("SELECT pg_has_role('recognition_api', 'side_role', 'MEMBER');"), 't')
        self.sql('REVOKE side_role FROM side_member GRANTED BY recognition_api;')
        self.apply(self.dsn_files())
        self.assertEqual(self.sql("SELECT pg_has_role('recognition_api', 'side_role', 'MEMBER');"), 'f')

    def test_public_cannot_connect_and_unknown_roles_are_untouched(self):
        self.sql("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bystander') "
                 "THEN CREATE ROLE bystander LOGIN PASSWORD 'bystander-key-0123456'; END IF; END $$;")
        self.apply(self.dsn_files())
        self.assertEqual(self.sql(f"SELECT has_database_privilege('bystander', '{DATABASE}', 'CONNECT');"), 'f')
        self.assertEqual(self.sql("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'bystander';"), 't')

    def test_bad_inputs_fail_before_anything_changes(self):
        self.apply(self.dsn_files())
        before = self.sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'recognition_api';")
        cases = {
            'user mismatch': (self.dsn_files(users={'recognition_api': 'recognition_worker'}), 'DSN user'),
            'readable by others': (self.dsn_files(mode=0o644), 'owner only'),
            'missing role': ({k: v for k, v in self.dsn_files().items() if k != 'attendance_api'}, 'missing'),
            'short password': (self.dsn_files(dict(KEYS, recognition_api='short')), 'URL-safe'),
        }
        for name, (files, message) in cases.items():
            with self.subTest(name):
                with self.assertRaises(roles.RoleError) as caught:
                    self.apply(files)
                self.assertIn(message, str(caught.exception))
        self.assertEqual(self.sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'recognition_api';"), before)

    def test_no_password_reaches_the_server_log(self):
        self.apply(self.dsn_files())
        log = self.log.read_text(encoding='utf-8', errors='replace')
        self.assertIn('SCRAM-SHA-256$4096:', log)  # the statements are logged...
        for key in KEYS.values():
            self.assertNotIn(key, log)  # ...with verifiers only


if __name__ == '__main__':
    unittest.main()
